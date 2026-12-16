# Split Pay

An educational web sandbox for studying UPI-style payment splitting and a merchant ledger, using **mock money only**.

> **For study only.** Split Pay does not connect to NPCI, any bank, any Payment Service Provider (PSP) or any live payment system. All balances, UTRs and transactions are synthetic. It uses demo authentication and is **not suitable for production or public deployment**. Splitting payments on live networks to avoid limits or fees may breach regulations.

## Features

- Payments above a configurable limit (`SPLIT_LIMIT`, default ₹2,000) are divided into chunks of at most the limit. Each chunk gets a random 12-digit mock UTR.
- The full amount is debited and credited **once**. The chunks are a recorded breakdown, not separate payments.
- **Customer:** sign in with a demo OTP, set a 4-digit PIN, pay by VPA, QR scan or simulated bank transfer (account number + IFSC), and view past transactions.
- **Merchant:** display a payment QR code, view received payments (live polling), see IST revenue totals and a 7-day chart, simulate payouts and export a CSV ledger.

## Tech stack

Python 3, Flask 3.0.0, SQLAlchemy, SQLite, HTML5, Jinja2, Tailwind CSS, JavaScript (GSAP, html5-qrcode, qrcode.js).

## Requirements

- Python 3.9 or newer
- pip
- A modern browser (Chrome, Edge or Firefox)

## Setup

```bash
# 1. Clone the repository
git clone https://github.com/adiityaverma/SplitPay.git
cd SplitPay

# 2. Create a virtual environment
python -m venv venv

# 3. Activate it
# macOS / Linux:
source venv/bin/activate
# Windows (PowerShell):
venv\Scripts\Activate.ps1
# Windows (cmd):
venv\Scripts\activate.bat

# 4. Install dependencies
pip install -r requirements.txt
```

The app serves HTTPS with a self-signed certificate (`ssl_context='adhoc'`), which needs the `cryptography` package. It must be listed in `requirements.txt`.

## Run

```bash
python app.py
```

Open **https://localhost:5001** in your browser.

The browser will warn about the self-signed certificate. Click **Advanced**, then **Proceed to localhost**. This is expected for the demo.

To scan a QR code with a phone, connect the phone to the same Wi-Fi network and open `https://<your-computer-IP>:5001`. Camera access needs a secure (HTTPS) context when the page is not on `localhost`.

The SQLite database `splitpay.db` is created automatically on first run, and a demo merchant account (`cafe.mocha@mockupi`) is seeded.

## Demo walkthrough

| Step | Action |
|---|---|
| 1 | Open `/login` and enter any 10-digit phone number |
| 2 | Enter the demo OTP **`123456`** |
| 3 | Choose a role (Customer or Merchant) at `/setup-pin` and set a 4-digit PIN |
| 4 | A new account starts with **₹10,000** of mock balance |
| 5 | As a customer, pay `cafe.mocha@mockupi` an amount above ₹2,000, for example ₹5,250. It is recorded as chunks `[2000, 2000, 1250]` with three UTRs |
| 6 | Sign in as a merchant to view revenue, settle a payout and download the CSV |

Your VPA has the form `user<last4>@mockupi`, where `<last4>` is the last four digits of your phone number.

## Configuration

| Setting | Default | Description |
|---|---|---|
| `SPLIT_LIMIT` | `2000` | Maximum chunk size in ₹ |
| `DATABASE_URL` | `sqlite:///splitpay.db` | Database connection string. Use `sqlite:///:memory:` for tests |

## Run the tests

```bash
pip install pytest
pytest -v
```

The current unit tests (`test_split.py`) cover the `split_amount` function only. They do **not** cover HTTP endpoints, bank/IFSC transfers, camera QR scanning, concurrency or the customer chunk view.

## Project structure

```
SplitPay/
├── app.py             # Flask app: routes, sessions, splitting, IST rollups, CSV
├── models.py          # SQLAlchemy models (users, transactions)
├── test_split.py      # pytest unit tests for split_amount
├── requirements.txt   # Python dependencies
├── templates/         # login.html, setup_pin.html, index.html, merchant.html
└── splitpay.db        # SQLite database (created at runtime)
```

## API routes

| Route | Purpose |
|---|---|
| `/login`, `/setup-pin` | Sign-in and PIN setup |
| `/api/pay` | Pay by VPA or QR |
| `/api/bank_transfer` | Simulated account + IFSC transfer |
| `/api/merchant/received` | Received payments (polled every 4 s) |
| `/api/merchant/stats` | Merchant statistics (polled every 10 s) |
| `/api/merchant/settle` | Simulated payout |
| `/api/merchant/export` | CSV export (`splitpay_received.csv`) |

## Known limitations

- Chunks are not separate payments. The wallet moves the full amount once, and partial failure or reversal of a single chunk is not modelled.
- Amounts are floats rounded to two decimals. Production systems should use integer paise or `Decimal`.
- UTRs are randomly generated, so uniqueness is not guaranteed.
- Demo security only: hard-coded OTP, unhashed PINs, a static `secret_key`, a self-signed certificate, no PIN-attempt limit and self-selected roles.
- VPAs can collide if two phone numbers share the last four digits.
- The customer chunk view may not render correctly. `index.html` splits the data on commas, while `app.py` stores JSON arrays and returns the key `splits` instead of `split_data`.
- No MDR or fee calculation is implemented, and no fee savings are claimed.

## Planned work

- Hash PINs (PBKDF2 or bcrypt), move secrets to environment variables and add expiring OTPs
- Use integer paise or `Decimal` for money
- Store each chunk as its own ledger row with a status
- Fix the chunk-view data format mismatch
- Add automated end-to-end and concurrency tests
- Add a configurable fee simulator and a ledger-vs-settlement reconciliation module

## License

Educational use only. <!-- Replace with a license of your choice (e.g. MIT) and add a LICENSE file. -->

## Authors

Aditya Verma, Praveen Kumar B, Adarsh S, B Pranav Swaroop and Bharath H N
Department of Computer Science and Engineering, AMC Engineering College, Bengaluru, Karnataka, India