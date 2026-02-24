from flask import Flask, jsonify, request, render_template
from datetime import datetime, date
import yfinance as yf
import psycopg2
from psycopg2.extras import RealDictCursor
import os
import logging

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)

DATABASE_URL = os.environ.get('DATABASE_URL')


def get_db():
    """Get database connection."""
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def init_db():
    """Initialize database table."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS options (
                    id SERIAL PRIMARY KEY,
                    ticker VARCHAR(10) NOT NULL,
                    expiration DATE NOT NULL,
                    strike DECIMAL(10, 2) NOT NULL,
                    sale_price DECIMAL(10, 4) NOT NULL,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            conn.commit()


def get_stock_price(ticker: str) -> float:
    """Fetch current stock price."""
    try:
        stock = yf.Ticker(ticker)
        price = stock.fast_info.get('lastPrice')
        logger.info(f"Stock price for {ticker}: {price}")
        return price
    except Exception as e:
        logger.error(f"Error fetching stock price for {ticker}: {e}")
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
            logger.warning(f"Strike {strike} not found for {ticker} {expiration}")
            return {"error": "Strike not found"}

        row = row.iloc[0]
        result = {
            "last_price": float(row['lastPrice']) if row['lastPrice'] else None,
            "bid": float(row['bid']) if row['bid'] else None,
            "ask": float(row['ask']) if row['ask'] else None,
            "volume": int(row['volume']) if row['volume'] and row['volume'] == row['volume'] else None,
            "open_interest": int(row['openInterest']) if row['openInterest'] and row['openInterest'] == row['openInterest'] else None,
        }
        logger.info(f"Option data for {ticker} {expiration} {strike}: {result}")
        return result
    except Exception as e:
        logger.error(f"Error fetching option data for {ticker} {expiration} {strike}: {e}")
        return {"error": str(e)}


def cleanup_expired_options():
    """Remove options that have expired."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM options WHERE expiration < %s', (date.today(),))
            deleted = cur.rowcount
            conn.commit()
    return deleted


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/options', methods=['GET'])
def get_options():
    """Get all tracked options with current prices."""
    # Clean up expired options first
    cleanup_expired_options()

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT * FROM options ORDER BY expiration ASC')
            options = cur.fetchall()

    # Cache stock prices to avoid duplicate calls for same ticker
    stock_prices = {}

    result = []
    for opt in options:
        ticker = opt['ticker']

        # Get stock price (cached)
        if ticker not in stock_prices:
            stock_prices[ticker] = get_stock_price(ticker)

        current_data = get_option_current_data(
            ticker,
            opt['expiration'].strftime('%Y-%m-%d'),
            float(opt['strike'])
        )

        pnl_percent = None
        if 'error' not in current_data and current_data.get('last_price'):
            sale_price = float(opt['sale_price'])
            # For sold options: profit when price goes down
            pnl_percent = ((sale_price - current_data['last_price']) / sale_price) * 100

        result.append({
            'id': opt['id'],
            'ticker': ticker,
            'stock_price': stock_prices[ticker],
            'expiration': opt['expiration'].strftime('%Y-%m-%d'),
            'strike': float(opt['strike']),
            'sale_price': float(opt['sale_price']),
            'current_price': current_data.get('last_price'),
            'bid': current_data.get('bid'),
            'ask': current_data.get('ask'),
            'pnl_percent': round(pnl_percent, 2) if pnl_percent is not None else None,
            'error': current_data.get('error'),
            'added_at': opt['added_at'].isoformat() if opt['added_at'] else None
        })

    return jsonify(result)


@app.route('/api/options', methods=['POST'])
def add_option():
    """Add a new option to track."""
    data = request.json

    required = ['ticker', 'expiration', 'strike', 'sale_price']
    for field in required:
        if field not in data:
            return jsonify({'error': f'Missing field: {field}'}), 400

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute('''
                INSERT INTO options (ticker, expiration, strike, sale_price)
                VALUES (%s, %s, %s, %s)
                RETURNING id
            ''', (
                data['ticker'].upper(),
                data['expiration'],
                float(data['strike']),
                float(data['sale_price'])
            ))
            new_id = cur.fetchone()['id']
            conn.commit()

    return jsonify({'id': new_id, 'message': 'Option added successfully'})


@app.route('/api/options/<int:option_id>', methods=['DELETE'])
def delete_option(option_id):
    """Delete a tracked option."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM options WHERE id = %s', (option_id,))
            if cur.rowcount > 0:
                conn.commit()
                return jsonify({'message': 'Option deleted successfully'})
    return jsonify({'error': 'Option not found'}), 404


@app.route('/api/test/<ticker>')
def test_ticker(ticker):
    """Test endpoint to debug Yahoo Finance connection."""
    result = {}
    try:
        stock = yf.Ticker(ticker.upper())
        result['fast_info'] = dict(stock.fast_info)
        result['options'] = list(stock.options)[:3] if stock.options else []
    except Exception as e:
        result['error'] = str(e)
    return jsonify(result)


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
    init_db()
    app.run(debug=True, port=5001)
