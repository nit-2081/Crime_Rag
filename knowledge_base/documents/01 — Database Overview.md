# 01 — Database Overview

## 1. Database Information

- **Database Name:** `DB_ICDS_CrimeKundli`
- **Database Type:** Microsoft SQL Server
- **Schema:** `dbo`
- **Purpose:** Database for the ICDS CrimeKundli system.

## 2. Database Overview

`DB_ICDS_CrimeKundli` is a structured relational database containing information related to crime records, criminal/person records, criminal investigations, identification, fingerprint records, and associated administrative and reference data.

The database contains multiple interconnected functional areas that support storing, managing, retrieving, and analyzing crime-related information.

The database schema includes **253 tables** under the `dbo` schema in the supplied schema script.

## 3. Major Functional Areas

Based on the available table definitions, the database covers the following functional areas:

### 3.1 Crime and Case Management

Contains information related to crime classifications, offences, cases, acts, sections, case disposal, and related criminal proceedings.

### 3.2 Person and Criminal Records

Contains personal, demographic, physical-description, and criminal-history-related information.

### 3.3 Criminal Identification

Contains identification-related records, including PIN records, identification details, and matching information.

### 3.4 Biometric Records

Contains biometric-related information, including:

- Fingerprints
- Palm prints
- Facial records
- Iris records
- Voice records
- Latent fingerprint and palm records
- Biometric templates

### 3.5 Geographic and Administrative Information

Contains reference information related to:

- States
- Districts
- Police stations
- Jail
- Administrative postings

### 3.6 Relationships and Associations

Contains information related to associates, family members, close relatives, friends, and other connections associated with person records.

### 3.7 System Administration and Audit

Contains user details, login information, logs, verification records, workflow-related information, and system activity records.

### 3.8 Reference and Master Data

Contains lookup and classification tables used throughout the database.

Examples include:

- Gender
- Religion
- Nationality
- Caste
- Education
- Occupation
- Marital status
- Crime classification
- Case status
- Disposal categories

## 4. Database Structure

The database follows a relational structure.

Its tables can broadly be understood in three categories:

1. **Transactional tables:** Store operational crime, case, person, identification, and related records.
2. **Master/reference tables:** Store predefined classifications, codes, names, and lookup values.
3. **Log and history tables:** Store historical changes, audit information, and system activities.

These categories are conceptual groupings based on table names and definitions. They are not necessarily explicit database classifications.

## 5. Knowledge Sources

The database documentation is maintained through the following source files:

| File                                     | Description                                                                            |
| ---------------------------------------- | -------------------------------------------------------------------------------------- |
| `01 DB_ICDS_CrimeKundli Schema.sql`      | Contains database table definitions, columns, data types, and primary key definitions. |
| `02 DB_ICDS_CrimeKundli Master Data.sql` | Contains SQL INSERT statements for database master/reference data.                     |

## 6. Important Instructions for AI Agents

When answering questions or generating SQL queries:

1. Understand the user's question before selecting database tables.
2. Identify the relevant entities and their corresponding tables.
3. Identify the required columns from the database schema.
4. Consider table relationships before generating JOIN operations.
5. Use business rules and data dictionary documentation when interpreting database fields.
6. Use master/reference tables when translating coded values into meaningful names.
7. Do not assume that similarly named columns represent the same entity or relationship.
8. Do not invent table names, column names, or relationships.
9. If the available documentation does not provide sufficient information, request clarification or indicate the missing information.

## 7. Documentation Structure

This overview is the starting point for understanding the database.

Additional documentation provides more detailed information:

- `02-entities.md` — Database entities and their corresponding tables.
- `03-relationships.md` — Relationships between database tables.
- `04-business-rules.md` — Business logic and domain-specific rules.
- `05-data-dictionary.md` — Column definitions, meanings, and data types.

---

**Document:** 01 — Database Overview\
**Database:** DB_ICDS_CrimeKundli\
**Source:** Supplied SQL schema and master data scripts
