from flask import Flask, jsonify, request, render_template
from datetime import datetime, date
import psycopg2
from psycopg2.extras import RealDictCursor
import os
import logging
from yahooquery import Ticker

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
        t = Ticker(ticker)
        # Try price first
        price_data = t.price.get(ticker, {})
        if isinstance(price_data, dict) and price_data.get('regularMarketPrice'):
            return price_data.get('regularMarketPrice')
        # Fallback to financial_data
        fin_data = t.financial_data.get(ticker, {})
        if isinstance(fin_data, dict) and fin_data.get('currentPrice'):
            return fin_data.get('currentPrice')
        # Fallback to summary_detail
        summary = t.summary_detail.get(ticker, {})
        if isinstance(summary, dict) and summary.get('previousClose'):
            return summary.get('previousClose')
        return None
    except Exception as e:
        logger.error(f"Error fetching stock price for {ticker}: {e}")
        return None


def get_option_expirations(ticker: str) -> list:
    """Fetch available option expiration dates."""
    try:
        t = Ticker(ticker)
        chain = t.option_chain
        if chain is None or (hasattr(chain, 'empty') and chain.empty):
            return []
        expirations = chain.index.get_level_values('expiration').unique()
        return [exp.strftime('%Y-%m-%d') for exp in expirations]
    except Exception as e:
        logger.error(f"Error fetching expirations for {ticker}: {e}")
        return []


def get_option_current_data(ticker: str, expiration: str, strike: float) -> dict:
    """Fetch current option data from Yahoo Finance."""
    try:
        t = Ticker(ticker)
        chain = t.option_chain

        if chain is None or (hasattr(chain, 'empty') and chain.empty):
            return {"error": "No options data available"}

        # Filter for calls at the specific expiration and strike
        exp_date = datetime.strptime(expiration, '%Y-%m-%d')

        # Reset index to make filtering easier
        df = chain.reset_index()

        # Filter for calls
        calls = df[df['optionType'] == 'calls']

        # Filter for expiration (compare dates)
        calls = calls[calls['expiration'].dt.strftime('%Y-%m-%d') == expiration]

        # Filter for strike
        row = calls[abs(calls['strike'] - strike) < 0.01]

        if row.empty:
            logger.warning(f"Strike {strike} not found for {ticker} {expiration}")
            return {"error": "Strike not found"}

        row = row.iloc[0]
        result = {
            "last_price": float(row['lastPrice']) if row['lastPrice'] and row['lastPrice'] == row['lastPrice'] else None,
            "bid": float(row['bid']) if row['bid'] and row['bid'] == row['bid'] else None,
            "ask": float(row['ask']) if row['ask'] and row['ask'] == row['ask'] else None,
            "volume": int(row['volume']) if row['volume'] and row['volume'] == row['volume'] else None,
            "open_interest": int(row['openInterest']) if row['openInterest'] and row['openInterest'] == row['openInterest'] else None,
        }
        logger.info(f"Option data for {ticker} {expiration} {strike}: {result}")
        return result
    except Exception as e:
        logger.error(f"Error fetching option data for {ticker} {expiration} {strike}: {e}")
        return {"error": str(e)}


def get_strikes_for_expiration(ticker: str, expiration: str) -> list:
    """Get available strikes for a specific expiration."""
    try:
        t = Ticker(ticker)
        chain = t.option_chain

        if chain is None or (hasattr(chain, 'empty') and chain.empty):
            return []

        df = chain.reset_index()
        calls = df[df['optionType'] == 'calls']
        calls = calls[calls['expiration'].dt.strftime('%Y-%m-%d') == expiration]

        return sorted(calls['strike'].unique().tolist())
    except Exception as e:
        logger.error(f"Error fetching strikes for {ticker} {expiration}: {e}")
        return []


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

    if not options:
        return jsonify([])

    # Get unique tickers
    tickers = list(set(opt['ticker'] for opt in options))

    # Batch fetch all data at once
    t = Ticker(tickers)

    # Get all stock prices - try multiple methods
    stock_prices = {}
    try:
        prices = t.price
        for ticker in tickers:
            price_data = prices.get(ticker, {})
            if isinstance(price_data, dict) and price_data.get('regularMarketPrice'):
                stock_prices[ticker] = price_data.get('regularMarketPrice')
    except Exception as e:
        logger.error(f"Error fetching batch prices: {e}")

    # Fallback for missing prices
    for ticker in tickers:
        if ticker not in stock_prices or stock_prices[ticker] is None:
            stock_prices[ticker] = get_stock_price(ticker)

    # Get all option chains in one call
    try:
        all_chains = t.option_chain
        if all_chains is not None and not (hasattr(all_chains, 'empty') and all_chains.empty):
            all_chains = all_chains.reset_index()
        else:
            all_chains = None
    except Exception as e:
        logger.error(f"Error fetching option chains: {e}")
        all_chains = None

    result = []
    for opt in options:
        ticker = opt['ticker']
        expiration = opt['expiration'].strftime('%Y-%m-%d')
        strike = float(opt['strike'])

        current_data = {"error": "No data"}

        if all_chains is not None:
            try:
                # Filter for this specific option
                calls = all_chains[
                    (all_chains['symbol'] == ticker) &
                    (all_chains['optionType'] == 'calls') &
                    (all_chains['expiration'].dt.strftime('%Y-%m-%d') == expiration) &
                    (abs(all_chains['strike'] - strike) < 0.01)
                ]

                if not calls.empty:
                    row = calls.iloc[0]
                    current_data = {
                        "last_price": float(row['lastPrice']) if row['lastPrice'] and row['lastPrice'] == row['lastPrice'] else None,
                        "bid": float(row['bid']) if row['bid'] and row['bid'] == row['bid'] else None,
                        "ask": float(row['ask']) if row['ask'] and row['ask'] == row['ask'] else None,
                    }
                else:
                    current_data = {"error": "Strike not found"}
            except Exception as e:
                logger.error(f"Error processing {ticker} {expiration} {strike}: {e}")
                current_data = {"error": str(e)}

        pnl_percent = None
        if 'error' not in current_data and current_data.get('last_price'):
            sale_price = float(opt['sale_price'])
            pnl_percent = ((sale_price - current_data['last_price']) / sale_price) * 100

        result.append({
            'id': opt['id'],
            'ticker': ticker,
            'stock_price': stock_prices.get(ticker),
            'expiration': expiration,
            'strike': strike,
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
        t = Ticker(ticker.upper())
        result['price_raw'] = str(t.price)[:500]
        result['stock_price'] = get_stock_price(ticker.upper())
        result['expirations'] = get_option_expirations(ticker.upper())[:5]
    except Exception as e:
        result['error'] = str(e)
    return jsonify(result)


@app.route('/api/expirations/<ticker>')
def get_expirations(ticker):
    """Get available expiration dates for a ticker."""
    try:
        expirations = get_option_expirations(ticker.upper())
        if not expirations:
            return jsonify({'error': 'No options found'}), 400
        return jsonify(expirations)
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/strikes/<ticker>/<expiration>')
def get_strikes(ticker, expiration):
    """Get available strikes for a ticker and expiration."""
    try:
        strikes = get_strikes_for_expiration(ticker.upper(), expiration)
        return jsonify(strikes)
    except Exception as e:
        return jsonify({'error': str(e)}), 400


if __name__ == '__main__':
    init_db()
    app.run(debug=True, port=5001)
