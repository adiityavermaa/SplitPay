import os
import re
import io
import csv
import json
import uuid
import random
from datetime import datetime, timedelta
from urllib.parse import unquote

from dotenv import load_dotenv
from flask import (Flask, render_template, request, jsonify,
                   session, redirect, Response)
from sqlalchemy import inspect, or_, update

from models import db, User, Transaction

load_dotenv()

app = Flask(__name__)

# ---------- Config ----------
db_url = os.environ.get('DATABASE_URL', 'sqlite:///splitpay.db')
if db_url.startswith('postgres://'):
    db_url = db_url.replace('postgres://', 'postgresql://', 1)
if db_url.startswith('postgresql://'):
    db_url = db_url.replace('postgresql://', 'postgresql+psycopg2://', 1)

app.config['SQLALCHEMY_DATABASE_URI'] = db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True, 'pool_recycle': 300}
app.secret_key = 'splitpay_super_secret_key'

db.init_app(app)

SPLIT_LIMIT = 2000
MDR_RATE = 0.004   # 0.4% (hypothetical)
MDR_CAP = 300
IST = timedelta(hours=5, minutes=30)
FIXED_OTP = '123456'


# ---------- DB init ----------
def init_db():
    db.create_all()
    inspector = inspect(db.engine)

    # Never drop data: stop and report if an existing table is outdated
    inspector = inspect(db.engine)
    for model in (User, Transaction):
        table = model.__table__
        existing = {c['name'] for c in inspector.get_columns(table.name)}
        missing = {c.name for c in table.columns} - existing
        if missing:
            raise RuntimeError(f"Table '{table.name}' lacks columns {sorted(missing)}; migrate it first")

    if not User.query.filter_by(upi_id='cafe.mocha@mockupi').first():
        db.session.add(User(phone='9999999999', upi_id='cafe.mocha@mockupi',
                            upi_pin='1234', balance=0.0, role='merchant'))
        db.session.commit()


# ---------- Helpers ----------
def current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    return db.session.get(User, uid)


def merchant_only():
    user = current_user()
    if user and user.role == 'merchant':
        return user
    return None


def home_for(user):
    return '/merchant' if user.role == 'merchant' else '/'


def clean_upi(value):
    """Accepts 'name@bank' or a full upi://pay?pa=name@bank&... string."""
    value = unquote(str(value or '')).strip()
    m = re.search(r'pa=([^&]+)', value)
    if m:
        value = m.group(1)
    return value.strip().lower()


def parse_amount(value):
    try:
        amt = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    return amt if amt > 0 else None


def split_amount(amount):
    chunks = []
    remaining = round(float(amount), 2)
    while remaining > SPLIT_LIMIT:
        chunks.append(float(SPLIT_LIMIT))
        remaining = round(remaining - SPLIT_LIMIT, 2)
    if remaining > 0:
        chunks.append(remaining)
    return chunks


def make_utr():
    return ''.join(random.choices('0123456789', k=12))


def to_ist(dt):
    return dt + IST if dt else None


def load_list(text):
    try:
        data = json.loads(text or '[]')
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def mdr_saved(txns):
    return round(sum(min(float(t.amount or 0) * MDR_RATE, MDR_CAP)
                     for t in txns if float(t.amount or 0) > SPLIT_LIMIT), 2)


def totals(txns):
    """Shared stats for a list of transactions."""
    today = (datetime.utcnow() + IST).date()
    week_start = today - timedelta(days=6)
    month_start = today.replace(day=1)

    t_today = t_week = t_month = t_total = 0.0
    chunks = 0
    daily = {(week_start + timedelta(days=i)): 0.0 for i in range(7)}

    for t in txns:
        amt = float(t.amount or 0)
        d = to_ist(t.timestamp).date()
        t_total += amt
        chunks += len(load_list(t.split_data))
        if d == today:
            t_today += amt
        if d >= week_start:
            t_week += amt
        if d >= month_start:
            t_month += amt
        if d in daily:
            daily[d] += amt

    count = len(txns)
    return {
        "today": round(t_today, 2),
        "week": round(t_week, 2),
        "month": round(t_month, 2),
        "total": round(t_total, 2),
        "count": count,
        "average": round(t_total / count, 2) if count else 0,
        "chunks": chunks,
        "daily": [{"label": d.strftime('%d/%m'), "amount": round(v, 2)}
                  for d, v in sorted(daily.items())],
    }


def debit(user, amount):
    """Atomically subtract amount; False if the balance is too low."""
    result = db.session.execute(
        update(User)
        .where(User.id == user.id, User.balance >= amount)
        .values(balance=User.balance - amount)
        .execution_options(synchronize_session=False))
    return result.rowcount == 1


def credit(user, amount):
    db.session.execute(
        update(User).where(User.id == user.id)
        .values(balance=User.balance + amount)
        .execution_options(synchronize_session=False))


def record_txn(sender, receiver, amount):
    chunks = split_amount(amount)
    utrs = [make_utr() for _ in chunks]
    txn = Transaction(txn_id=uuid.uuid4().hex[:8], sender_upi=sender,
                      receiver_upi=receiver, amount=amount,
                      split_data=json.dumps(chunks), split_utrs=json.dumps(utrs))
    db.session.add(txn)
    return txn, chunks, utrs


def csv_response(rows, header, filename):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype='text/csv',
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


# ---------- Pages ----------
@app.route('/')
def index():
    user = current_user()
    if not user:
        return redirect('/login')
    if not user.upi_pin:
        return redirect('/setup-pin')
    if user.role == 'merchant':
        return redirect('/merchant')
    txns = (Transaction.query
            .filter(or_(Transaction.sender_upi == user.upi_id,
                        Transaction.receiver_upi == user.upi_id))
            .order_by(Transaction.id.desc()).limit(50).all())
    return render_template('index.html', user=user, upi_id=user.upi_id, transactions=txns)


@app.route('/login')
def login():
    user = current_user()
    if user and user.upi_pin:
        return redirect(home_for(user))
    return render_template('login.html')


@app.route('/setup-pin')
def setup_pin():
    user = current_user()
    if not user:
        return redirect('/login')
    if user.upi_pin:
        return redirect(home_for(user))
    return render_template('setup_pin.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')


@app.route('/merchant')
def merchant():
    user = current_user()
    if not user:
        return redirect('/login')
    if user.role != 'merchant':
        return redirect('/')
    return render_template('merchant.html', merchant_upi=user.upi_id)


# ---------- Auth APIs ----------
@app.route('/api/request-otp', methods=['POST'])
def request_otp():
    data = request.get_json(silent=True) or {}
    phone = str(data.get('phone', '')).strip()
    if not (phone.isdigit() and len(phone) == 10):
        return jsonify({"status": "error", "message": "Enter a valid 10-digit phone number"}), 400
    return jsonify({"status": "success", "message": "OTP sent"})


@app.route('/api/verify-otp', methods=['POST'])
def verify_otp():
    data = request.get_json(silent=True) or {}
    phone = str(data.get('phone', '')).strip()
    otp = str(data.get('otp', '')).strip()

    if not (phone.isdigit() and len(phone) == 10):
        return jsonify({"status": "error", "message": "Invalid phone number"}), 400
    if otp != FIXED_OTP:
        return jsonify({"status": "error", "message": "Invalid OTP"}), 400

    user = User.query.filter_by(phone=phone).first()
    if not user:
        upi_id = f"user{phone[-4:]}@mockupi"
        if User.query.filter_by(upi_id=upi_id).first():
            upi_id = f"user{phone[-6:]}@mockupi"
        if User.query.filter_by(upi_id=upi_id).first():
            upi_id = f"user{phone}@mockupi"
        user = User(phone=phone, upi_id=upi_id, role='customer')
        db.session.add(user)
        db.session.commit()

    session['user_id'] = user.id
    redirect_to = home_for(user) if user.upi_pin else '/setup-pin'
    return jsonify({"status": "success", "redirect": redirect_to})


@app.route('/api/set-pin', methods=['POST'])
def set_pin():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401
    if user.upi_pin:
        return jsonify({"status": "error", "message": "PIN already set"}), 400

    data = request.get_json(silent=True) or {}
    pin = str(data.get('pin') or data.get('upi_pin') or '').strip()
    role = str(data.get('role') or 'customer').strip().lower()

    if not (pin.isdigit() and len(pin) == 4):
        return jsonify({"status": "error", "message": "PIN must be 4 digits"}), 400
    if role not in ('customer', 'merchant'):
        role = 'customer'

    user.upi_pin = pin
    user.role = role
    db.session.commit()
    return jsonify({"status": "success", "redirect": home_for(user)})


# ---------- Wallet APIs ----------
@app.route('/api/get-balance')
def get_balance():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401
    return jsonify({"status": "success", "upi_id": user.upi_id})


@app.route('/api/check-balance', methods=['POST'])
def check_balance():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401
    data = request.get_json(silent=True) or {}
    pin = str(data.get('pin', '')).strip()
    if not user.upi_pin or pin != user.upi_pin:
        return jsonify({"status": "error", "message": "Incorrect UPI PIN"}), 403
    return jsonify({"status": "success", "balance": round(float(user.balance or 0), 2)})


@app.route('/api/pay', methods=['POST'])
def pay():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401

    data = request.get_json(silent=True) or {}
    receiver_id = clean_upi(data.get('receiver') or data.get('receiver_upi') or data.get('upi_id'))
    amount = parse_amount(data.get('amount'))
    pin = str(data.get('pin', '')).strip()

    if not user.upi_pin or pin != user.upi_pin:
        return jsonify({"status": "error", "message": "Incorrect UPI PIN"}), 403
    if amount is None:
        return jsonify({"status": "error", "message": "Enter a valid amount"}), 400

    receiver = User.query.filter_by(upi_id=receiver_id).first()
    if not receiver:
        return jsonify({"status": "error", "message": f"Receiver not found: '{receiver_id}'"}), 404
    if receiver.id == user.id:
        return jsonify({"status": "error", "message": "You cannot pay yourself"}), 400
    if not debit(user, amount):
        db.session.rollback()
        return jsonify({"status": "error", "message": "Insufficient balance"}), 400

    credit(receiver, amount)
    txn, chunks, utrs = record_txn(user.upi_id, receiver.upi_id, amount)
    db.session.commit()

    return jsonify({"status": "success", "txn_id": txn.txn_id,
                    "splits": chunks, "utrs": utrs, "amount": amount})


@app.route('/api/bank_transfer', methods=['POST'])
def bank_transfer():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401

    data = request.get_json(silent=True) or {}
    account_no = str(data.get('account_no', '')).strip()
    ifsc = str(data.get('ifsc', '')).strip().upper()
    amount = parse_amount(data.get('amount'))
    pin = str(data.get('pin', '')).strip()

    if not user.upi_pin or pin != user.upi_pin:
        return jsonify({"status": "error", "message": "Incorrect UPI PIN"}), 403
    if not account_no or not ifsc:
        return jsonify({"status": "error", "message": "Account number and IFSC required"}), 400
    if amount is None:
        return jsonify({"status": "error", "message": "Enter a valid amount"}), 400
    if not debit(user, amount):
        db.session.rollback()
        return jsonify({"status": "error", "message": "Insufficient balance"}), 400

    txn, chunks, utrs = record_txn(user.upi_id, f"BANK-{account_no}", amount)
    db.session.commit()

    return jsonify({"status": "success", "txn_id": txn.txn_id,
                    "splits": chunks, "utrs": utrs, "amount": amount})


# ---------- Merchant APIs ----------
@app.route('/api/merchant/received')
def merchant_received():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    txns = (Transaction.query.filter_by(receiver_upi=user.upi_id)
            .order_by(Transaction.id.desc()).limit(50).all())
    out = [{
        "txn_id": t.txn_id,
        "sender": t.sender_upi,
        "amount": t.amount,
        "splits": load_list(t.split_data),
        "utrs": load_list(t.split_utrs),
        "timestamp": to_ist(t.timestamp).strftime('%d %b %Y, %I:%M %p'),
    } for t in txns]
    return jsonify({"status": "success",
                    "balance": round(float(user.balance or 0), 2),
                    "transactions": out})


@app.route('/api/merchant/stats')
def merchant_stats():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    txns = Transaction.query.filter_by(receiver_upi=user.upi_id).all()
    data = totals(txns)
    data.update({
        "status": "success",
        "balance": round(float(user.balance or 0), 2),
        "bank_account": user.bank_account or '',
        "ifsc_code": user.ifsc_code or '',
    })
    return jsonify(data)


@app.route('/api/merchant/saved')
def merchant_saved():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    txns = Transaction.query.filter_by(receiver_upi=user.upi_id).all()
    return jsonify({"status": "success", "saved": mdr_saved(txns)})


@app.route('/api/merchant/export')
def merchant_export():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    txns = (Transaction.query.filter_by(receiver_upi=user.upi_id)
            .order_by(Transaction.id.desc()).all())
    rows = [[to_ist(t.timestamp).strftime('%Y-%m-%d %H:%M:%S'), t.txn_id, t.sender_upi,
             t.amount, len(load_list(t.split_data)), ' | '.join(load_list(t.split_utrs))]
            for t in txns]
    return csv_response(rows, ['Date (IST)', 'Txn ID', 'From', 'Amount', 'Chunks', 'UTRs'],
                        'merchant_payments.csv')


@app.route('/api/merchant/settle', methods=['POST'])
def merchant_settle():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    data = request.get_json(silent=True) or {}
    account_no = str(data.get('account_no', '')).strip()
    ifsc = str(data.get('ifsc', '')).strip().upper()
    amount = parse_amount(data.get('amount'))
    pin = str(data.get('pin', '')).strip()

    if not user.upi_pin or pin != user.upi_pin:
        return jsonify({"status": "error", "message": "Incorrect UPI PIN"}), 403
    if not account_no or not ifsc:
        return jsonify({"status": "error", "message": "Account number and IFSC required"}), 400
    if amount is None:
        return jsonify({"status": "error", "message": "Enter a valid amount"}), 400
    if not debit(user, amount):
        db.session.rollback()
        return jsonify({"status": "error", "message": "Insufficient balance"}), 400

    user.bank_account = account_no
    user.ifsc_code = ifsc
    record_txn(user.upi_id, f"BANK-{account_no}", amount)
    db.session.commit()

    return jsonify({"status": "success", "message": f"₹{amount:,.2f} settled to account {account_no}"})


@app.route('/api/merchant/settlements')
def merchant_settlements():
    user = merchant_only()
    if not user:
        return jsonify({"status": "error", "message": "Merchants only"}), 403

    txns = (Transaction.query
            .filter(Transaction.sender_upi == user.upi_id,
                    Transaction.receiver_upi.like('BANK-%'))
            .order_by(Transaction.id.desc()).limit(50).all())
    out = [{
        "txn_id": t.txn_id,
        "account": t.receiver_upi.replace('BANK-', '', 1),
        "amount": t.amount,
        "utrs": load_list(t.split_utrs),
        "timestamp": to_ist(t.timestamp).strftime('%d %b %Y, %I:%M %p'),
    } for t in txns]
    return jsonify({"status": "success", "settlements": out})


# ---------- Customer APIs ----------
@app.route('/api/user/history')
def user_history():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401

    txns = (Transaction.query
            .filter(or_(Transaction.sender_upi == user.upi_id,
                        Transaction.receiver_upi == user.upi_id))
            .order_by(Transaction.id.desc()).limit(100).all())

    out = []
    for t in txns:
        sent = t.sender_upi == user.upi_id
        out.append({
            "txn_id": t.txn_id,
            "direction": "sent" if sent else "received",
            "counterparty": t.receiver_upi if sent else t.sender_upi,
            "amount": t.amount,
            "splits": load_list(t.split_data),
            "utrs": load_list(t.split_utrs),
            "timestamp": to_ist(t.timestamp).strftime('%d %b %Y, %I:%M %p'),
        })
    return jsonify({"status": "success", "transactions": out})


@app.route('/api/user/stats')
def user_stats():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401

    txns = Transaction.query.filter_by(sender_upi=user.upi_id).all()
    data = totals(txns)
    data.pop('daily', None)
    data['saved'] = mdr_saved(txns)
    data['status'] = 'success'
    return jsonify(data)


@app.route('/api/user/export')
def user_export():
    user = current_user()
    if not user:
        return jsonify({"status": "error", "message": "Not logged in"}), 401

    txns = (Transaction.query
            .filter(or_(Transaction.sender_upi == user.upi_id,
                        Transaction.receiver_upi == user.upi_id))
            .order_by(Transaction.id.desc()).all())
    rows = []
    for t in txns:
        sent = t.sender_upi == user.upi_id
        rows.append([to_ist(t.timestamp).strftime('%Y-%m-%d %H:%M:%S'), t.txn_id,
                     'Sent' if sent else 'Received',
                     t.receiver_upi if sent else t.sender_upi,
                     t.amount, len(load_list(t.split_data)),
                     ' | '.join(load_list(t.split_utrs))])
    return csv_response(rows, ['Date (IST)', 'Txn ID', 'Type', 'Counterparty',
                               'Amount', 'Chunks', 'UTRs'], 'my_transactions.csv')


# ---------- Run ----------
with app.app_context():
    init_db()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001, debug=True, ssl_context='adhoc')