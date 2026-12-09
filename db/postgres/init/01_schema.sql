-- Enable pgvector extension for semantic search (used in Phase 4+)
CREATE EXTENSION IF NOT EXISTS vector;

-- Structured reference & transactional tables
CREATE TABLE IF NOT EXISTS regions (
    region_id SERIAL PRIMARY KEY,
    region_name VARCHAR(50) NOT NULL UNIQUE,
    manager_name VARCHAR(100) NOT NULL,
    country VARCHAR(50) NOT NULL DEFAULT 'USA'
);

CREATE TABLE IF NOT EXISTS products (
    product_id SERIAL PRIMARY KEY,
    sku VARCHAR(32) NOT NULL UNIQUE,
    product_name VARCHAR(120) NOT NULL,
    category VARCHAR(60) NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    cost_price NUMERIC(10, 2) NOT NULL CHECK (cost_price >= 0)
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id SERIAL PRIMARY KEY,
    customer_name VARCHAR(120) NOT NULL,
    segment VARCHAR(40) NOT NULL CHECK (segment IN ('Enterprise', 'SMB', 'Consumer')),
    region_id INTEGER NOT NULL REFERENCES regions(region_id),
    joined_date DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS sales (
    sale_id SERIAL PRIMARY KEY,
    sale_date DATE NOT NULL,
    region_id INTEGER NOT NULL REFERENCES regions(region_id),
    product_id INTEGER NOT NULL REFERENCES products(product_id),
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    revenue NUMERIC(12, 2) NOT NULL CHECK (revenue >= 0),
    discount_pct NUMERIC(5, 2) NOT NULL DEFAULT 0.00,
    status VARCHAR(24) NOT NULL DEFAULT 'completed' CHECK (status IN ('completed', 'refunded', 'cancelled'))
);

-- Query audit log table (populated by backend in Phase 2+)
CREATE TABLE IF NOT EXISTS query_logs (
    log_id SERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source_db VARCHAR(20) NOT NULL CHECK (source_db IN ('postgres', 'mongodb', 'pgvector')),
    query_text TEXT NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('approved', 'blocked', 'executed', 'failed')),
    blocked_reason TEXT,
    row_count INTEGER,
    execution_ms NUMERIC(10, 2)
);

CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(sale_date);
CREATE INDEX IF NOT EXISTS idx_sales_region_date ON sales(region_id, sale_date);
CREATE INDEX IF NOT EXISTS idx_sales_product ON sales(product_id);
