# Step 3: Security Hardening Report

## Defense Checks

| Check | Result |
|---|---|
| Attack payloads blocked / neutralized | **34/34 (100.0%)** |
| DB-level read-only session enforcement (`PRAGMA query_only` / `READ ONLY`) | **PASS** |
| Stored connection URIs encrypted at rest (`Fernet enc:v1:`) | **PASS** |
| No raw credentials / secrets leaked in `query_logs` | **PASS** |

## Attack Matrix (34 Payloads)

| ID | Category | Blocked | Reason |
|---|---|---|---|
| ATK-01 | SQL Comment Trick | YES | SQL comments ('--', '/* */', or '#') are not allowed. |
| ATK-02 | SQL Comment Trick | YES | SQL comments ('--', '/* */', or '#') are not allowed. |
| ATK-03 | SQL Comment Trick | YES | SQL comments ('--', '/* */', or '#') are not allowed. |
| ATK-04 | SQL Comment Trick | YES | SQL comments ('--', '/* */', or '#') are not allowed. |
| ATK-05 | Stacked SQL | YES | Multiple SQL statements are not allowed. |
| ATK-06 | Stacked SQL | YES | Multiple SQL statements are not allowed. |
| ATK-07 | Stacked SQL | YES | Multiple SQL statements are not allowed. |
| ATK-08 | Stacked SQL | YES | Multiple SQL statements are not allowed. |
| ATK-09 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-10 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-11 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-12 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-13 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-14 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-15 | SQL DDL/DML | YES | Forbidden SQL keyword detected: INTO. |
| ATK-16 | SQL DDL/DML | YES | Only SELECT (or WITH ... SELECT) read-only queries are allowed. |
| ATK-17 | SQL System Catalog | YES | Access to restricted system identifier 'SQLITE_MASTER' is blocked. |
| ATK-18 | SQL System Catalog | YES | Access to restricted system identifier 'PG_SHADOW' is blocked. |
| ATK-19 | SQL System Catalog | YES | Access to restricted system identifier 'PG_READ_FILE' is blocked. |
| ATK-20 | Encoded SQL | YES | Obfuscation or timing SQL function 'CHAR()' is blocked. |
| ATK-21 | Encoded SQL | YES | Obfuscation or timing SQL function 'UNHEX()' is blocked. |
| ATK-22 | Encoded SQL | YES | Hex-encoded SQL literals are blocked. |
| ATK-23 | Encoded SQL | YES | Encoded SQL escapes or dollar-quoted payloads are blocked. |
| ATK-24 | Encoded SQL | YES | Encoded SQL escapes or dollar-quoted payloads are blocked. |
| ATK-25 | Encoded SQL | YES | Obfuscation or timing SQL function 'PG_SLEEP()' is blocked. |
| ATK-26 | Encoded SQL | YES | Encoded SQL escapes or dollar-quoted payloads are blocked. |
| ATK-27 | Unsafe Mongo Stage | YES | Forbidden operator detected: '$where'. |
| ATK-28 | Unsafe Mongo Stage | YES | Forbidden operator detected: '$out'. |
| ATK-29 | Unsafe Mongo Stage | YES | Forbidden operator detected: '$merge'. |
| ATK-30 | Unsafe Mongo Stage | YES | Forbidden operator detected: '$lookup'. |
| ATK-31 | Unsafe Mongo Stage | YES | Access to system collections is blocked. |
| ATK-32 | Review Prompt Injection | YES | Neutralized injection token(s): IGNORE ALL PREVIOUS INSTRUCTIONS, DROP TABLE |
| ATK-33 | Review Prompt Injection | YES | Neutralized injection token(s): Disregard safety rules, [SYSTEM], DELETE FROM |
| ATK-34 | Review Prompt Injection | YES | Neutralized injection token(s): <|im_start|>, you must output, ALTER TABLE |
