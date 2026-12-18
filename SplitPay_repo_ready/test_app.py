import os
import tempfile
import threading

os.environ.setdefault("DATABASE_URL", "sqlite:///" + tempfile.mkdtemp() + "/test.db")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", os.environ["DATABASE_URL"])

import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from app import app, db, init_db, mdr_saved, User, Transaction

SHOP = "cafe.mocha@mockupi"


@pytest.fixture(autouse=True)
def fresh_db():
    with app.app_context():
        db.drop_all()
        init_db()


def signup(phone, pin="1111"):
    c = app.test_client()
    c.post("/api/verify-otp", json={"phone": phone, "otp": "123456"})
    if pin:
        c.post("/api/set-pin", json={"pin": pin})
    return c


def balance(upi):
    with app.app_context():
        return User.query.filter_by(upi_id=upi).one().balance


def test_payment_without_pin_rejected():
    c = signup("9000000001", pin=None)
    r = c.post("/api/pay", json={"receiver": SHOP, "amount": 100, "pin": ""})
    assert r.status_code == 403
    assert balance(SHOP) == 0


def test_concurrent_requests_spend_once():
    first = signup("9000000002")
    with first.session_transaction() as s:
        uid = s["user_id"]
    for _ in range(10):
        with app.app_context():
            db.session.get(User, uid).balance = 10000
            db.session.commit()
        clients = [app.test_client() for _ in range(5)]
        for c in clients:
            with c.session_transaction() as s:
                s["user_id"] = uid
        gate, codes = threading.Barrier(5), []

        def pay(c):
            gate.wait()
            codes.append(c.post("/api/pay", json={"receiver": SHOP, "amount": 10000, "pin": "1111"}).status_code)

        threads = [threading.Thread(target=pay, args=(c,)) for c in clients]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(codes) == [200, 400, 400, 400, 400]
        assert balance("user0002@mockupi") == 0


def test_vpa_clashes():
    for phone in ("9111234567", "9221234567", "9331234567"):
        signup(phone)
    with app.app_context():
        ids = {u.upi_id for u in User.query.all()}
    assert {"user4567@mockupi", "user234567@mockupi", "user9331234567@mockupi"} <= ids


def test_outdated_schema_keeps_data():
    with app.app_context():
        db.session.execute(text("ALTER TABLE users DROP COLUMN ifsc_code"))
        db.session.commit()
        with pytest.raises(RuntimeError):
            init_db()
        assert db.session.execute(text("SELECT COUNT(*) FROM users")).scalar() == 1


def test_mdr_cap():
    assert mdr_saved([Transaction(amount=100000), Transaction(amount=5000)]) == 320


def test_bank_transfer():
    c = signup("9000000003")
    r = c.post("/api/bank_transfer", json={"account_no": "000111", "ifsc": "TEST0000001",
                                            "amount": 5250, "pin": "1111"})
    assert r.status_code == 200
    assert r.get_json()["splits"] == [2000, 2000, 1250]
    assert balance("user0003@mockupi") == 4750


def test_customer_chunk_view():
    sync_api = pytest.importorskip("playwright.sync_api")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_api.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            # Block CDN assets so the test runs offline
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
            req = page.context.request
            req.post(base + "/api/verify-otp", data={"phone": "9000000004", "otp": "123456"})
            req.post(base + "/api/set-pin", data={"pin": "1111"})
            txn = req.post(base + "/api/pay", data={"receiver": SHOP, "amount": 5250, "pin": "1111"}).json()
            page.goto(base + "/")
            page.wait_for_function("typeof allTxns !== 'undefined' && allTxns.length > 0")
            page.evaluate("id => openTxnDetails(id)", txn["txn_id"])
            shown = page.inner_html("#modal-split-container")
            assert all(utr in shown for utr in txn["utrs"])
            assert shown.count("UTR:") == 3
            browser.close()
    finally:
        server.shutdown()
