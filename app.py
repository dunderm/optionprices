from flask import Flask, jsonify, request, render_template
from datetime import datetime, date
import yfinance as yf
import uuid

app = Flask(__name__)

# In-memory database
options_db = {}


def get_stock_price(ticker: str) -> float:
    """Fetch current stock price."""
    try:
        stock = yf.Ticker(ticker)
        return stock.fast_info['lastPrice']
    except:
        return None


def get_option_current_data(ticker: str, expiration: str, strike: float) -> dict:
    """Fetch current option data from Yahoo Finance."""
    try:
        stock = yf.Ticker(ticker)
        opts = stock.option_chain(expiration)
        calls = opts.calls

        # Find the specific strike
        row = calls[calls['strike'] == strike]
        if row.empty:
            return {"error": "Strike not found"}

        row = row.iloc[0]
        return {
            "last_price": float(row['lastPrice']) if row['lastPrice'] else None,
            "bid": float(row['bid']) if row['bid'] else None,
            "ask": float(row['ask']) if row['ask'] else None,
            "volume": int(row['volume']) if row['volume'] and row['volume'] == row['volume'] else None,
            "open_interest": int(row['openInterest']) if row['openInterest'] and row['openInterest'] == row['openInterest'] else None,
        }
    except Exception as e:
        return {"error": str(e)}


def cleanup_expired_options():
    """Remove options that have expired."""
    today = date.today()
    expired_ids = [
        oid for oid, opt in options_db.items()
        if datetime.strptime(opt['expiration'], '%Y-%m-%d').date() < today
    ]
    for oid in expired_ids:
        del options_db[oid]
    return len(expired_ids)


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/options', methods=['GET'])
def get_options():
    """Get all tracked options with current prices."""
    # Clean up expired options first
    cleanup_expired_options()

    # Cache stock prices to avoid duplicate calls for same ticker
    stock_prices = {}

    result = []
    for oid, opt in options_db.items():
        ticker = opt['ticker']

        # Get stock price (cached)
        if ticker not in stock_prices:
            stock_prices[ticker] = get_stock_price(ticker)

        current_data = get_option_current_data(
            ticker,
            opt['expiration'],
            opt['strike']
        )

        pnl_percent = None
        if 'error' not in current_data and current_data.get('last_price'):
            # For sold options: profit when price goes down
            pnl_percent = ((opt['sale_price'] - current_data['last_price']) / opt['sale_price']) * 100

        result.append({
            'id': oid,
            'ticker': ticker,
            'stock_price': stock_prices[ticker],
            'expiration': opt['expiration'],
            'strike': opt['strike'],
            'sale_price': opt['sale_price'],
            'current_price': current_data.get('last_price'),
            'bid': current_data.get('bid'),
            'ask': current_data.get('ask'),
            'pnl_percent': round(pnl_percent, 2) if pnl_percent is not None else None,
            'error': current_data.get('error'),
            'added_at': opt['added_at']
        })

    # Sort by expiration date (sooner first)
    result.sort(key=lambda x: x['expiration'])

    return jsonify(result)


@app.route('/api/options', methods=['POST'])
def add_option():
    """Add a new option to track."""
    data = request.json

    required = ['ticker', 'expiration', 'strike', 'sale_price']
    for field in required:
        if field not in data:
            return jsonify({'error': f'Missing field: {field}'}), 400

    oid = str(uuid.uuid4())
    options_db[oid] = {
        'ticker': data['ticker'].upper(),
        'expiration': data['expiration'],
        'strike': float(data['strike']),
        'sale_price': float(data['sale_price']),
        'added_at': datetime.now().isoformat()
    }

    return jsonify({'id': oid, 'message': 'Option added successfully'})


@app.route('/api/options/<option_id>', methods=['DELETE'])
def delete_option(option_id):
    """Delete a tracked option."""
    if option_id in options_db:
        del options_db[option_id]
        return jsonify({'message': 'Option deleted successfully'})
    return jsonify({'error': 'Option not found'}), 404


@app.route('/api/expirations/<ticker>')
def get_expirations(ticker):
    """Get available expiration dates for a ticker."""
    try:
        stock = yf.Ticker(ticker.upper())
        expirations = stock.options
        return jsonify(list(expirations))
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/strikes/<ticker>/<expiration>')
def get_strikes(ticker, expiration):
    """Get available strikes for a ticker and expiration."""
    try:
        stock = yf.Ticker(ticker.upper())
        opts = stock.option_chain(expiration)
        strikes = opts.calls['strike'].tolist()
        return jsonify(strikes)
    except Exception as e:
        return jsonify({'error': str(e)}), 400


if __name__ == '__main__':
    app.run(debug=True, port=5001)
