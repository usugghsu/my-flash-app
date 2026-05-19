import sqlite3

def create_database():
    conn = sqlite3.connect('erp_database.db')
    cursor = conn.cursor()

    # Sales table
    cursor.execute('CREATE TABLE IF NOT EXISTS sales (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, customer_name TEXT, mobile TEXT, item_name TEXT, qty INTEGER, price INTEGER, total INTEGER)')
    
    # Products table
    cursor.execute('CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, item_code TEXT UNIQUE, item_name TEXT, buy_price INTEGER DEFAULT 0, sell_price INTEGER DEFAULT 0, stock INTEGER DEFAULT 0)')
    
    # Purchases table (memo_no অ্যাড করা হয়েছে)
    cursor.execute('CREATE TABLE IF NOT EXISTS purchases (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, pur_no TEXT, memo_no TEXT, party_name TEXT, item_name TEXT, qty INTEGER, buy_price INTEGER, total_cost INTEGER)')
    
    # Parties table
    cursor.execute('CREATE TABLE IF NOT EXISTS parties (id INTEGER PRIMARY KEY AUTOINCREMENT, party_code TEXT UNIQUE NOT NULL, party_name TEXT NOT NULL, mobile TEXT NOT NULL, address TEXT)')
    
    # Users table
    cursor.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password TEXT, role TEXT)')

    conn.commit()
    conn.close()
    print("✅ models.py: All tables are in sync with app.py!")

if __name__ == '__main__':
    create_database()