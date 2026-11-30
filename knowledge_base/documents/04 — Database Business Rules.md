# 04 — Database Business Rules

## 1. Purpose

This document defines the business interpretation rules that AI agents must follow when understanding user questions and generating SQL queries for `DB_ICDS_CrimeKundli`.

It helps the agents understand:

- How person and crime records should be interpreted.
- How age and gender information should be retrieved.
- How crime classifications should be interpreted.
- How coded values should be translated into meaningful descriptions.
- How multiple records associated with a person should be handled.
- How to avoid incorrect counts and duplicate results.

## 2. Person Identification Rules

### 2.1 Person Identifier

- `PID` is the primary identifier used to associate a person with their related records.
- Use `tblCADB_Personal` as the main source of personal information.
- Use `PID` to retrieve associated physical, criminal history, family, friend, associate, and case information.
- Do not assume that a person's name uniquely identifies them.

### 2.2 Person Information

Use the following tables depending on the requested information:

| Information | Table | Column |
|---|---|---|
| Person name | `tblCADB_Personal` | FullName |
| First name | `tblCADB_Personal` | FirstName |
| Last name | `tblCADB_Personal` | LastName |
| Date of birth | `tblCADB_Personal` | BirthDate |
| Age | `tblCADB_Personal` | Age |
| Gender | `tblCADB_Physical` | GenderCode |
| Height | `tblCADB_Physical` | HeightInCM |

## 3. Age-Related Rules

Age information is available in `tblCADB_Personal`.

Relevant columns:

- `Age`
- `BirthDate`
- `BirthYear`

Rules:

1. Use the `Age` column when the user asks for the age recorded in the database.
2. Use `BirthDate` when a date-of-birth-based calculation is explicitly required.
3. Do not assume that the stored `Age` is always the person's current age.
4. If calculating current age, calculate it using the birth date and current date.
5. Handle missing birth dates appropriately.
6. Do not use `BirthYear` as an exact birth date.

Example question:

"Find female persons whose recorded age is between 20 and 25."

Relevant tables:

- `tblCADB_Personal`
- `tblCADB_Physical`
- `Gender`

The age condition should use the `Age` column, and gender should be obtained through `GenderCode`.

## 4. Gender-Related Rules

Gender information is stored in:

- `tblCADB_Physical.GenderCode`
- `Gender.GenderCode`

Rules:

1. Retrieve gender using `tblCADB_Physical`.
2. Join the `Gender` master table to obtain the readable gender description.
3. Do not assume gender codes such as `1` or `2` without checking the master data.
4. Apply gender filters using the appropriate master-table code or description.

## 5. Crime and Case Rules

### 5.1 Person and Case Distinction

A person and a crime/case record are different entities.

- `tblCADB_Personal` represents persons.
- `tblCADB_PCI` represents previous case involvement records.

A single person may have multiple PCI records.

Therefore:

- Count persons using distinct `PID`.
- Count PCI records using the appropriate PCI record key.
- Do not treat every PCI record as a unique person.

### 5.2 PCI Record Identification

`tblCADB_PCI` uses a composite primary key:

- `PID`
- `SNo`

When connecting PCI detail tables, use the appropriate composite relationship.

### 5.3 FIR Information

FIR-related information is stored in `tblCADB_PCI`.

Relevant columns:

- `FIR_No`
- `FIR_Date`
- `FIR_Year`
- `FIR_State`
- `FIR_District`
- `FIR_PS`

Rules:

1. Use `FIR_No` when filtering by FIR number.
2. Use `FIR_Date` for date-based filtering.
3. Use `FIR_Year` when filtering by FIR year.
4. Use State, District, and Police Station master tables for readable geographical information.
5. Do not assume FIR number alone uniquely identifies a record.

## 6. Crime Classification Rules

Crime classification information is available through:

- `tblCADB_PCI_MajorMinorHead`
- `CrimeMajor`
- `CrimeMinor`
- `CrimeMethod`

Rules:

1. Use `tblCADB_PCI_MajorMinorHead` to retrieve crime classification associated with a PCI record.
2. Use `CrimeMajor` for major crime descriptions.
3. Use `CrimeMinor` for minor crime descriptions.
4. Use `CrimeMethod` for crime method descriptions.
5. Use the appropriate composite keys when joining master tables.
6. Do not guess crime codes based on names or assumptions.
7. When a user mentions a crime category in natural language, identify the corresponding master-data value before generating SQL.

## 7. Act and Section Rules

Act and section information is available in `tblCADB_PCI_ActSection`.

Relevant columns:

- `PID`
- `PCI_SNo`
- `SNo`
- `SectionID`
- `ActName`
- `UnderSection`

Rules:

1. Use `PID` and `PCI_SNo` to associate act/section records with the correct PCI record.
2. Use `SectionID` to retrieve the corresponding section information from `SectionDetails`.
3. Do not assume `UnderSection` is a unique identifier.
4. A single PCI record may contain multiple act and section records.

## 8. Family and Association Rules

The database maintains separate tables for different person relationships.

| Relationship | Table |
|---|---|
| Family members | `tblCADB_Family` |
| Close relatives | `tblCADB_CloseRelative` |
| Friends | `tblCADB_Friend` |
| Associates | `tblCADB_Associate` |
| Sureties | `tblCADB_Surities` |
| Stolen property receivers | `tblCADB_StolenPropertyReceiver` |

Rules:

1. Use the appropriate table according to the relationship requested.
2. Use `PID` to associate these records with the relevant person.
3. Use `RelationCode` with the `Relation` master table where applicable.
4. Use `AssociateCode` with the `Association` master table.
5. Do not combine different relationship categories unless requested.
6. Remember that one person may have multiple records in these tables.

## 9. Master and Reference Data Rules

Many database columns store numeric codes instead of descriptive values.

Examples:

| Code Column | Master Table |
|---|---|
| GenderCode | Gender |
| RelationCode | Relation |
| NationalityCode | Nationality |
| ReligionCode | Religion |
| CasteCode | Caste |
| EducationCode | Education |
| OccupationCode | Occupation |
| MaritalStatusCode | MaritalStatus |
| CrimeMajorCodes | CrimeMajor |
| CrimeMinorCodes | CrimeMinor |
| CrimeMethodCodes | CrimeMethod |

Rules:

1. Use the corresponding master table when descriptive values are required.
2. Never assume the meaning of an unknown code.
3. Verify code values against the master data.
4. Consider composite keys when joining master tables.
5. Avoid unnecessary master-table joins when the user only requests numeric codes.

## 10. NULL and Missing Data Rules

The supplied dataset report identifies columns with different NULL percentages.

Rules:

1. Do not assume that every record contains all information.
2. Use `IS NULL` or `IS NOT NULL` for missing-value conditions.
3. Do not automatically interpret NULL as zero.
4. Do not replace missing values with invented descriptions.
5. Consider NULL values when calculating percentages and aggregates.
6. Use LEFT JOIN when optional related information should not eliminate the main record.

Example:

If the user asks for persons with missing mobile numbers, use:

```sql
WHERE MobileNo IS NULL
```

If the user asks for persons with available mobile numbers:

```sql
WHERE MobileNo IS NOT NULL
```

## 11. Multiple Values in a Single Column

Some columns contain multiple codes in a single field.

Examples from the supplied dataset:

- `CrimeMajorCodes`
- `CrimeMinorCodes`
- `CrimeMethodCodes`
- `EyeTypeCodes`
- `MouthTypeCodes`
- `FaceTypeCodes`
- `CrimeSpecialFeatureCodes`

The Excel report includes example values such as:

- `30$54`
- `1$12`
- `458$-1`

Rules:

1. Do not assume these columns contain a single numeric code.
2. Do not perform ordinary equality joins against multi-value fields without understanding their encoding.
3. Identify the delimiter and storage format before filtering or joining.
4. Do not split or interpret codes based on assumptions.
5. Use the appropriate SQL parsing approach only after validating the format.

## 12. Counting and Aggregation Rules

The SQL Agent must understand what the user wants to count.

| User asks for | Counting approach |
|---|---|
| Number of persons | `COUNT(DISTINCT PID)` |
| Number of case records | Count PCI records using their composite key |
| Number of family records | Count family detail records |
| Number of friends | Count friend detail records |
| Number of associates | Count associate detail records |
| Number of crime sections | Count relevant act/section detail records |

Important rules:

1. Do not use `COUNT(*)` blindly after joining multiple one-to-many tables.
2. Avoid duplicate person counts.
3. Use `COUNT(DISTINCT PID)` when counting unique persons.
4. Use appropriate composite keys when counting detail records.
5. Avoid unnecessary joins that multiply rows.

## 13. Multiple One-to-Many Relationships

A person can have multiple records in different detail tables.

For example:

- One person may have multiple PCI records.
- One person may have multiple family records.
- One person may have multiple friends.
- One person may have multiple associates.

Joining multiple detail tables directly can produce duplicate combinations.

The SQL Agent should use:

- CTEs
- Subqueries
- EXISTS
- Aggregation

Choose the appropriate approach according to the user's question.

## 14. Date-Related Rules

The database contains several date-related columns.

Examples:

| Table | Column |
|---|---|
| `tblCADB_Personal` | BirthDate |
| `tblCADB_Personal` | DossierDate |
| `tblCADB_PCI` | FIR_Date |
| `tblCADB_PCI` | ArrestDate |
| `tblCADB_PreventiveAction` | ActionDate |
| `tblCADB_CriminalHistory` | InterogationDate |

Rules:

1. Use the appropriate date column for the requested event.
2. Apply date-range conditions using SQL date comparisons.
3. Do not confuse FIR date with arrest date.
4. Do not infer event dates from record creation timestamps.

## 15. Excluded Table Rules

The SQL Agent and Knowledge Retrieval Agent must follow the explicit excluded-table list in `02-entities.md`.

- Never retrieve excluded tables as query candidates.
- Never use excluded tables in JOIN operations.
- Never generate SQL against excluded tables.
- If a question requires excluded data, explain that the requested information is outside the chatbot's supported database scope.

## 16. General Instructions for AI Agents

1. Understand the user's intent before selecting tables.
2. Identify whether the question concerns persons, cases, crimes, relationships, or geographical information.
3. Retrieve the required entities and relationships.
4. Check column definitions and master mappings.
5. Apply the correct counting logic.
6. Handle NULL values properly.
7. Avoid duplicate results caused by one-to-many joins.
8. Do not invent business rules or code meanings.
9. Use only permitted tables.
10. Ask for clarification when the user's question is ambiguous.

## 17. Rules Requiring Further Business Confirmation

The supplied SQL schema and Excel dataset report do not establish the following application-level rules:

- Whether stored `Age` is updated regularly.
- The exact meaning of every dossier status value such as `C` and `N`.
- The complete business interpretation of every crime status code.
- Whether multi-value code columns always use `$` as their delimiter.
- The exact business meaning of every criminal classification.
- Whether certain case statuses should be considered active, disposed, or pending.
- The official definition of a unique crime/case across different police stations.

These rules should be confirmed before they are used for automatic SQL generation.

---

**Document:** 04 — Database Business Rules  
**Database:** `DB_ICDS_CrimeKundli`  
**Sources:** Supplied SQL schema and `dataset details.xlsx`  
**Status:** Initial business-rule documentation; application-specific rules require further confirmation.
