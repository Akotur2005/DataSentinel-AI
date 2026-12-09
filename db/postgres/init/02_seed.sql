-- Seed regions
INSERT INTO regions (region_name, manager_name, country) VALUES
    ('North', 'Elena Vance', 'USA'),
    ('South', 'Marcus Thorne', 'USA'),
    ('East', 'Priya Nair', 'USA'),
    ('West', 'David Kim', 'USA')
ON CONFLICT (region_name) DO NOTHING;

-- Seed products
INSERT INTO products (sku, product_name, category, unit_price, cost_price) VALUES
    ('DS-HUB-100', 'Sentinel Smart Hub', 'Hardware', 299.00, 145.00),
    ('DS-CAM-200', 'VisionEdge 4K Camera', 'Hardware', 199.00, 92.00),
    ('DS-DOC-300', 'ProDock USB-C Station', 'Accessories', 149.00, 65.00),
    ('DS-CLD-400', 'CloudSync Annual Plan', 'Software', 480.00, 60.00),
    ('DS-SEN-500', 'TempGuard IoT Sensor', 'Hardware', 89.00, 34.00),
    ('DS-SUP-600', 'Priority Care Pack', 'Services', 120.00, 25.00)
ON CONFLICT (sku) DO NOTHING;

-- Seed customers
INSERT INTO customers (customer_name, segment, region_id, joined_date) VALUES
    ('Apex Logistics', 'Enterprise', 1, '2024-03-15'),
    ('NorthStar Retail', 'SMB', 1, '2024-07-01'),
    ('Lakeview Clinics', 'Enterprise', 1, '2025-01-12'),
    ('Magnolia Supply Co', 'Enterprise', 2, '2024-02-20'),
    ('Gulf Coast Builders', 'SMB', 2, '2024-09-10'),
    ('Peachtree Foods', 'Enterprise', 2, '2025-02-05'),
    ('Atlantic Freight', 'Enterprise', 3, '2024-05-18'),
    ('Beacon Media', 'SMB', 3, '2024-11-22'),
    ('Harbor Tech Labs', 'Consumer', 3, '2025-03-04'),
    ('Sierra BioSystems', 'Enterprise', 4, '2024-01-30'),
    ('Pacific Wave Goods', 'SMB', 4, '2024-08-14'),
    ('Redwood Studio', 'Consumer', 4, '2025-04-01');

-- Seed sales (Jan 2026 - Jun 2026)
-- Note: South region experiences a clear drop and elevated refunds/cancellations in May-June 2026.
INSERT INTO sales (sale_date, region_id, product_id, customer_id, quantity, revenue, discount_pct, status) VALUES
    -- January 2026
    ('2026-01-08', 1, 1, 1, 15, 4485.00, 0.00, 'completed'),
    ('2026-01-14', 1, 4, 2, 10, 4800.00, 0.00, 'completed'),
    ('2026-01-10', 2, 1, 4, 18, 5382.00, 0.00, 'completed'),
    ('2026-01-21', 2, 3, 5, 22, 3278.00, 0.00, 'completed'),
    ('2026-01-11', 3, 2, 7, 20, 3980.00, 0.00, 'completed'),
    ('2026-01-19', 4, 4, 10, 12, 5760.00, 0.00, 'completed'),

    -- February 2026
    ('2026-02-06', 1, 2, 3, 20, 3980.00, 0.00, 'completed'),
    ('2026-02-18', 1, 3, 1, 25, 3538.75, 5.00, 'completed'),
    ('2026-02-09', 2, 1, 6, 16, 4784.00, 0.00, 'completed'),
    ('2026-02-24', 2, 4, 4, 8, 3840.00, 0.00, 'completed'),
    ('2026-02-15', 3, 5, 8, 35, 3115.00, 0.00, 'completed'),
    ('2026-02-20', 4, 1, 11, 18, 5382.00, 0.00, 'completed'),

    -- March 2026
    ('2026-03-05', 1, 4, 1, 14, 6720.00, 0.00, 'completed'),
    ('2026-03-17', 1, 5, 2, 40, 3560.00, 0.00, 'completed'),
    ('2026-03-12', 2, 2, 4, 24, 4776.00, 0.00, 'completed'),
    ('2026-03-22', 2, 3, 5, 28, 4172.00, 0.00, 'completed'),
    ('2026-03-14', 3, 1, 7, 16, 4784.00, 0.00, 'completed'),
    ('2026-03-25', 4, 2, 10, 26, 5174.00, 0.00, 'completed'),

    -- April 2026
    ('2026-04-04', 1, 1, 3, 20, 5980.00, 0.00, 'completed'),
    ('2026-04-16', 1, 6, 1, 25, 3000.00, 0.00, 'completed'),
    ('2026-04-07', 2, 1, 6, 15, 4485.00, 0.00, 'completed'),
    ('2026-04-19', 2, 4, 4, 9, 4320.00, 0.00, 'completed'),
    ('2026-04-12', 3, 4, 7, 12, 5760.00, 0.00, 'completed'),
    ('2026-04-21', 4, 3, 11, 30, 4470.00, 0.00, 'completed'),

    -- May 2026 (South drops sharply + refunds begin)
    ('2026-05-03', 1, 4, 1, 16, 7680.00, 0.00, 'completed'),
    ('2026-05-14', 1, 2, 2, 24, 4776.00, 0.00, 'completed'),
    ('2026-05-08', 2, 1, 4, 6, 1794.00, 0.00, 'refunded'),
    ('2026-05-15', 2, 3, 5, 10, 1341.00, 10.00, 'completed'),
    ('2026-05-23', 2, 2, 6, 5, 995.00, 0.00, 'cancelled'),
    ('2026-05-11', 3, 1, 7, 19, 5681.00, 0.00, 'completed'),
    ('2026-05-20', 4, 4, 10, 15, 7200.00, 0.00, 'completed'),

    -- June 2026 (South remains depressed; North/East/West grow)
    ('2026-06-05', 1, 1, 1, 24, 7176.00, 0.00, 'completed'),
    ('2026-06-18', 1, 4, 3, 14, 6720.00, 0.00, 'completed'),
    ('2026-06-09', 2, 5, 5, 12, 961.20, 10.00, 'completed'),
    ('2026-06-14', 2, 3, 4, 8, 1072.80, 10.00, 'refunded'),
    ('2026-06-22', 2, 1, 6, 4, 1196.00, 0.00, 'completed'),
    ('2026-06-10', 3, 4, 8, 14, 6720.00, 0.00, 'completed'),
    ('2026-06-19', 4, 1, 10, 24, 7176.00, 0.00, 'completed'),
    ('2026-06-25', 4, 2, 12, 22, 4378.00, 0.00, 'completed');
