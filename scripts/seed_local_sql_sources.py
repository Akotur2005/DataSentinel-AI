"""Seed local SQLite replicas for Sales Warehouse, Northwind, and ClassicModels and link them in audit_logs.db."""

import sqlite3
from pathlib import Path

from datasentinel.db.audit import load_saved_sources, replace_saved_sources


def _reset_sqlite_db(db_path: Path, ddl: str, seed_steps: list[tuple[str, list[tuple]]]) -> None:
    """Create or refresh a SQLite database idempotently from DDL and row batches."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(ddl)
        for sql_stmt, rows in seed_steps:
            conn.executemany(sql_stmt, rows)
        conn.commit()


def seed_sales_warehouse(db_path: Path) -> None:
    """Create local SQLite Sales Warehouse schema matching Sales/Products/Customers."""
    ddl = """
    CREATE TABLE Customers (
        CustomerID INTEGER PRIMARY KEY,
        FirstName TEXT NOT NULL,
        LastName TEXT NOT NULL,
        City TEXT NOT NULL,
        Country TEXT NOT NULL
    );
    CREATE TABLE Products (
        ProductID INTEGER PRIMARY KEY,
        Name TEXT NOT NULL,
        Category TEXT NOT NULL,
        Price REAL NOT NULL
    );
    CREATE TABLE Sales (
        SalesID INTEGER PRIMARY KEY,
        SalesPersonID INTEGER NOT NULL,
        CustomerID INTEGER NOT NULL REFERENCES Customers(CustomerID),
        ProductID INTEGER NOT NULL REFERENCES Products(ProductID),
        Quantity INTEGER NOT NULL,
        SaleDate TEXT NOT NULL
    );
    """
    customers = [
        (1, "Liam", "Carter", "London", "UK"),
        (2, "Sophia", "Patel", "New York", "USA"),
        (3, "Noah", "Kim", "Seattle", "USA"),
        (4, "Olivia", "Brooks", "London", "UK"),
        (5, "Ethan", "Wright", "San Diego", "USA"),
        (6, "Mia", "Davis", "New York", "USA"),
        (7, "Lucas", "Reed", "Austin", "USA"),
        (8, "Ava", "Torres", "Seattle", "USA"),
    ]
    products = [
        (1, "Laptop Pro 16", "Hardware", 1850.00),
        (2, "4K Studio Monitor", "Hardware", 680.00),
        (3, "Ergonomic Chair", "Furniture", 420.00),
        (4, "Noise-Canceling Headset", "Accessories", 310.00),
        (5, "USB-C Docking Station", "Accessories", 240.00),
        (6, "Mechanical Keyboard", "Accessories", 160.00),
    ]
    sales = [
        (1, 101, 1, 1, 6, "2025-10-04"),
        (2, 102, 2, 1, 5, "2025-10-08"),
        (3, 103, 3, 2, 9, "2025-10-15"),
        (4, 101, 4, 3, 12, "2025-10-22"),
        (5, 104, 5, 1, 4, "2025-11-02"),
        (6, 102, 6, 2, 11, "2025-11-09"),
        (7, 101, 1, 2, 7, "2025-11-14"),
        (8, 103, 3, 4, 15, "2025-11-19"),
        (9, 105, 7, 5, 14, "2025-11-24"),
        (10, 102, 2, 3, 8, "2025-11-28"),
        (11, 101, 4, 1, 4, "2025-12-01"),
        (12, 103, 8, 6, 20, "2025-12-03"),
        (13, 104, 5, 4, 10, "2025-12-05"),
        (14, 102, 6, 1, 3, "2025-12-08"),
        (15, 101, 1, 3, 6, "2025-12-10"),
    ]
    _reset_sqlite_db(
        db_path,
        ddl,
        [
            ("INSERT INTO Customers VALUES (?, ?, ?, ?, ?)", customers),
            ("INSERT INTO Products VALUES (?, ?, ?, ?)", products),
            ("INSERT INTO Sales VALUES (?, ?, ?, ?, ?, ?)", sales),
        ],
    )


def seed_northwind(db_path: Path) -> None:
    """Create local SQLite Northwind schema matching Orders/Order Details/Products/Customers."""
    ddl = """
    CREATE TABLE Customers (
        CustomerID TEXT PRIMARY KEY,
        CompanyName TEXT NOT NULL,
        ContactName TEXT NOT NULL,
        City TEXT NOT NULL,
        Country TEXT NOT NULL
    );
    CREATE TABLE Products (
        ProductID INTEGER PRIMARY KEY,
        ProductName TEXT NOT NULL,
        Category TEXT NOT NULL,
        UnitPrice REAL NOT NULL
    );
    CREATE TABLE Orders (
        OrderID INTEGER PRIMARY KEY,
        CustomerID TEXT NOT NULL REFERENCES Customers(CustomerID),
        OrderDate TEXT NOT NULL,
        ShipCity TEXT NOT NULL,
        ShipCountry TEXT NOT NULL
    );
    CREATE TABLE "Order Details" (
        OrderID INTEGER NOT NULL REFERENCES Orders(OrderID),
        ProductID INTEGER NOT NULL REFERENCES Products(ProductID),
        UnitPrice REAL NOT NULL,
        Quantity INTEGER NOT NULL,
        Discount REAL NOT NULL DEFAULT 0.0,
        PRIMARY KEY (OrderID, ProductID)
    );
    """
    customers = [
        ("AROUT", "Around the Horn", "Thomas Hardy", "London", "UK"),
        ("EASTC", "Eastern Connection", "Ann Devon", "London", "UK"),
        ("GREAL", "Great Lakes Food Market", "Howard Snyder", "Seattle", "USA"),
        ("SAVEA", "Save-a-lot Markets", "Jose Pavarotti", "New York", "USA"),
        ("ALFKI", "Alfreds Futterkiste", "Maria Anders", "Berlin", "Germany"),
        ("BOTTM", "Bottom-Dollar Markets", "Elizabeth Lincoln", "Seattle", "USA"),
    ]
    products = [
        (1, "Cote de Blaye", "Beverages", 263.50),
        (2, "Thuringer Rostbratwurst", "Meat/Poultry", 123.79),
        (3, "Raclette Courdavault", "Dairy Products", 55.00),
        (4, "Tarte au sucre", "Confections", 49.30),
        (5, "Gnocchi di nonna Alice", "Grains/Cereals", 38.00),
        (6, "Camembert Pierrot", "Dairy Products", 34.00),
    ]
    orders = [
        (10248, "AROUT", "2025-10-05", "London", "UK"),
        (10249, "SAVEA", "2025-10-12", "New York", "USA"),
        (10250, "GREAL", "2025-10-20", "Seattle", "USA"),
        (10251, "EASTC", "2025-11-01", "London", "UK"),
        (10252, "SAVEA", "2025-11-11", "New York", "USA"),
        (10253, "ALFKI", "2025-11-18", "Berlin", "Germany"),
        (10254, "BOTTM", "2025-11-26", "Seattle", "USA"),
        (10255, "AROUT", "2025-12-02", "London", "UK"),
        (10256, "SAVEA", "2025-12-07", "New York", "USA"),
        (10257, "EASTC", "2025-12-11", "London", "UK"),
    ]
    details = [
        (10248, 1, 263.50, 24, 0.05),
        (10248, 3, 55.00, 40, 0.00),
        (10249, 1, 263.50, 30, 0.10),
        (10249, 2, 123.79, 25, 0.00),
        (10250, 2, 123.79, 32, 0.05),
        (10250, 4, 49.30, 45, 0.00),
        (10251, 1, 263.50, 20, 0.00),
        (10251, 5, 38.00, 60, 0.10),
        (10252, 3, 55.00, 55, 0.05),
        (10252, 6, 34.00, 70, 0.00),
        (10253, 2, 123.79, 22, 0.10),
        (10254, 4, 49.30, 50, 0.05),
        (10255, 1, 263.50, 18, 0.00),
        (10256, 2, 123.79, 35, 0.05),
        (10257, 3, 55.00, 48, 0.00),
    ]
    _reset_sqlite_db(
        db_path,
        ddl,
        [
            ("INSERT INTO Customers VALUES (?, ?, ?, ?, ?)", customers),
            ("INSERT INTO Products VALUES (?, ?, ?, ?)", products),
            ("INSERT INTO Orders VALUES (?, ?, ?, ?, ?)", orders),
            ('INSERT INTO "Order Details" VALUES (?, ?, ?, ?, ?)', details),
        ],
    )


def seed_classicmodels(db_path: Path) -> None:
    """Create local SQLite ClassicModels schema matching offices/employees/customers/products/orders/orderdetails."""
    ddl = """
    CREATE TABLE offices (
        officeCode TEXT PRIMARY KEY,
        city TEXT NOT NULL,
        country TEXT NOT NULL
    );
    CREATE TABLE employees (
        employeeNumber INTEGER PRIMARY KEY,
        firstName TEXT NOT NULL,
        lastName TEXT NOT NULL,
        officeCode TEXT NOT NULL REFERENCES offices(officeCode)
    );
    CREATE TABLE customers (
        customerNumber INTEGER PRIMARY KEY,
        customerName TEXT NOT NULL,
        city TEXT NOT NULL,
        country TEXT NOT NULL,
        salesRepEmployeeNumber INTEGER REFERENCES employees(employeeNumber)
    );
    CREATE TABLE products (
        productCode TEXT PRIMARY KEY,
        productName TEXT NOT NULL,
        productLine TEXT NOT NULL,
        buyPrice REAL NOT NULL,
        MSRP REAL NOT NULL
    );
    CREATE TABLE orders (
        orderNumber INTEGER PRIMARY KEY,
        orderDate TEXT NOT NULL,
        status TEXT NOT NULL,
        customerNumber INTEGER NOT NULL REFERENCES customers(customerNumber)
    );
    CREATE TABLE orderdetails (
        orderNumber INTEGER NOT NULL REFERENCES orders(orderNumber),
        productCode TEXT NOT NULL REFERENCES products(productCode),
        quantityOrdered INTEGER NOT NULL,
        priceEach REAL NOT NULL,
        PRIMARY KEY (orderNumber, productCode)
    );
    """
    offices = [
        ("1", "San Francisco", "USA"),
        ("2", "New York", "USA"),
        ("3", "London", "UK"),
        ("4", "Paris", "France"),
        ("5", "Tokyo", "Japan"),
    ]
    employees = [
        (1001, "Diane", "Murphy", "1"),
        (1002, "George", "Vanauf", "2"),
        (1003, "Larry", "Bott", "3"),
        (1004, "Gerard", "Bondur", "4"),
        (1005, "Mami", "Nishi", "5"),
    ]
    customers = [
        (141, "Euro+ Shopping Channel", "London", "UK", 1003),
        (124, "Mini Gifts Distributors Ltd.", "New York", "USA", 1002),
        (187, "AV Stores, Co.", "London", "UK", 1003),
        (148, "Dragon Souveniers, Ltd.", "Tokyo", "Japan", 1005),
        (131, "Land of Toys Inc.", "New York", "USA", 1002),
        (119, "La Rochelle Gifts", "Paris", "France", 1004),
    ]
    products = [
        ("S18_1749", "1952 Alpine Renault 1300", "Classic Cars", 98.58, 214.30),
        ("S12_1108", "2001 Ferrari Enzo", "Classic Cars", 95.59, 207.80),
        ("S10_1949", "1968 Ford Mustang", "Classic Cars", 95.34, 194.57),
        ("S18_3232", "1992 Ferrari 360 Spider red", "Classic Cars", 77.90, 169.34),
        ("S18_2238", "1998 Chrysler Plymouth Prowler", "Classic Cars", 101.51, 163.73),
        ("S24_3856", "1956 Porsche 356A Coupe", "Classic Cars", 98.30, 140.43),
    ]
    orders = [
        (10100, "2025-10-06", "Shipped", 141),
        (10101, "2025-10-14", "Shipped", 124),
        (10102, "2025-10-25", "Shipped", 187),
        (10103, "2025-11-04", "Shipped", 141),
        (10104, "2025-11-12", "Shipped", 131),
        (10105, "2025-11-21", "Shipped", 148),
        (10106, "2025-11-29", "Shipped", 119),
        (10107, "2025-12-04", "Shipped", 124),
        (10108, "2025-12-09", "Shipped", 141),
    ]
    details = [
        (10100, "S18_1749", 45, 208.50),
        (10100, "S12_1108", 38, 199.00),
        (10101, "S10_1949", 42, 189.20),
        (10101, "S18_3232", 50, 165.00),
        (10102, "S18_1749", 30, 205.00),
        (10103, "S12_1108", 48, 201.50),
        (10103, "S18_2238", 36, 158.00),
        (10104, "S10_1949", 40, 190.00),
        (10105, "S24_3856", 55, 138.00),
        (10106, "S18_3232", 44, 164.50),
        (10107, "S18_1749", 35, 210.00),
        (10108, "S12_1108", 41, 203.00),
    ]
    _reset_sqlite_db(
        db_path,
        ddl,
        [
            ("INSERT INTO offices VALUES (?, ?, ?)", offices),
            ("INSERT INTO employees VALUES (?, ?, ?, ?)", employees),
            ("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers),
            ("INSERT INTO products VALUES (?, ?, ?, ?, ?)", products),
            ("INSERT INTO orders VALUES (?, ?, ?, ?)", orders),
            ("INSERT INTO orderdetails VALUES (?, ?, ?, ?)", details),
        ],
    )


def update_saved_sql_sources() -> None:
    """Point Sales Warehouse, Northwind, and ClassicModels to local SQLite files while keeping other sources intact."""
    uri_by_name = {
        "Sales Warehouse": "sqlite:///data/sales_warehouse.db",
        "Northwind": "sqlite:///data/northwind.db",
        "ClassicModels": "sqlite:///data/classicmodels.db",
    }
    sources = load_saved_sources()
    for src in sources:
        if src.get("source_type") == "structured" and src.get("name") in uri_by_name:
            src["uri"] = uri_by_name[src["name"]]
            src["included"] = True
    replace_saved_sources(sources)


def main() -> None:
    data_dir = Path("data")
    seed_sales_warehouse(data_dir / "sales_warehouse.db")
    seed_northwind(data_dir / "northwind.db")
    seed_classicmodels(data_dir / "classicmodels.db")
    update_saved_sql_sources()
    print("Seeded Sales Warehouse, Northwind, and ClassicModels SQLite DBs and updated saved_sources.")


if __name__ == "__main__":
    main()
