# 03 — Database Relationships

## 1. Purpose

This document describes how tables in `DB_ICDS_CrimeKundli` are connected.

It provides relationship information to the Knowledge Retrieval Agent and SQL Agent so they can identify the correct JOIN conditions when generating SQL queries.

The document covers:

- Person-to-detail table relationships.
- Crime and case relationships.
- Composite primary keys.
- Master/reference table relationships.
- Geographic relationships.
- Important JOIN rules and restrictions.

## 2. Important Database Structure

The supplied SQL schema defines primary keys but does not declare foreign-key constraints.

Therefore, relationships in this document are classified as:

1. **Primary-key structure:** Directly confirmed from SQL schema definitions.
2. **Documented relationship:** Identified through the Excel column mapping and matching identifiers.
3. **Inferred relationship:** Based on matching columns and database structure, requiring validation against live data or application logic.

The AI agents must not treat every matching column as a confirmed foreign key.

## 3. Core Person Relationship

The central person identifier is `PID`.

`tblCADB_Personal` is the primary person table.

The following tables contain additional information associated with a person.

| Table | Join Column | Relationship |
|---|---|---|
| `tblCADB_Personal` | PID | Primary person record |
| `tblCADB_Physical` | PID | Physical characteristics |
| `tblCADB_CriminalHistory` | PID | Criminal history |
| `tblCADB_ModusOperandi` | PID | Criminal methods and patterns |
| `tblCADB_DossierRecordStatus` | PID | Dossier section status |
| `tblCADB_PCI` | PID | Previous case involvement |
| `tblCADB_Family` | PID | Family members |
| `tblCADB_CloseRelative` | PID | Close relatives |
| `tblCADB_Friend` | PID | Friends |
| `tblCADB_Associate` | PID | Associates |
| `tblCADB_Surities` | PID | Sureties |
| `tblCADB_PreventiveAction` | PID | Preventive actions |
| `tblCADB_StolenPropertyReceiver` | PID | Stolen-property receiver information |

### 3.1 Basic Person JOIN

```sql
SELECT
    p.PID,
    p.FullName,
    ph.HeightInCM
FROM dbo.tblCADB_Personal p
LEFT JOIN dbo.tblCADB_Physical ph
    ON p.PID = ph.PID;
```

This retrieves personal information along with physical characteristics.

### 3.2 Person and Criminal History JOIN

```sql
SELECT
    p.PID,
    p.FullName,
    ch.InterogationDate,
    ch.OfficerName,
    ch.GangName
FROM dbo.tblCADB_Personal p
LEFT JOIN dbo.tblCADB_CriminalHistory ch
    ON p.PID = ch.PID;
```

### 3.3 Important Note

Several person-related tables use `PID` as their primary key, while other tables use a composite primary key containing `PID` and `SNo`.

The SQL Agent must inspect the primary-key structure before joining tables.

## 4. Crime and Case Relationships

### 4.1 Previous Case Involvement

`tblCADB_PCI` stores previous case involvement information.

Its primary key consists of:

- `PID`
- `SNo`

This means one person can have multiple PCI records.

| Table | Column | Relationship |
|---|---|---|
| `tblCADB_Personal` | PID | Person identifier |
| `tblCADB_PCI` | PID | Person identifier |
| `tblCADB_PCI` | SNo | Case record serial number |

The relationship between personal information and PCI is based on `PID`.

```sql
SELECT
    p.PID,
    p.FullName,
    pci.SNo,
    pci.FIR_No,
    pci.FIR_Date,
    pci.FIR_Year
FROM dbo.tblCADB_Personal p
INNER JOIN dbo.tblCADB_PCI pci
    ON p.PID = pci.PID;
```

### 4.2 PCI Act and Section Relationship

`tblCADB_PCI_ActSection` stores act and section information associated with PCI records.

Its composite primary key is:

- `PID`
- `PCI_SNo`
- `SNo`

The relationship with `tblCADB_PCI` uses:

| PCI | PCI_ActSection |
|---|---|
| PID | PID |
| SNo | PCI_SNo |

JOIN condition:

```sql
ON pci.PID = act.PID
AND pci.SNo = act.PCI_SNo
```

Example:

```sql
SELECT
    pci.PID,
    pci.SNo,
    pci.FIR_No,
    act.ActName,
    act.UnderSection
FROM dbo.tblCADB_PCI pci
INNER JOIN dbo.tblCADB_PCI_ActSection act
    ON pci.PID = act.PID
    AND pci.SNo = act.PCI_SNo;
```

### 4.3 PCI Major and Minor Crime Classification

`tblCADB_PCI_MajorMinorHead` stores crime classification information associated with PCI records.

Its composite primary key is:

- `PID`
- `PCI_SNo`
- `SNo`

Relationship with `tblCADB_PCI`:

```sql
ON pci.PID = mm.PID
AND pci.SNo = mm.PCI_SNo
```

Relationship with crime master tables:

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_PCI_MajorMinorHead` | MajorCode | `CrimeMajor` | MajorCode |
| `tblCADB_PCI_MajorMinorHead` | MinorCode | `CrimeMinor` | MinorCode |
| `tblCADB_PCI_MajorMinorHead` | MethodCode | `CrimeMethod` | MethodCode |

**Important:** `CrimeMinor` and `CrimeMethod` have composite primary keys that include `MajorCode`.

Therefore, their joins must use the major code as well.

```sql
LEFT JOIN dbo.CrimeMajor cm
    ON mm.MajorCode = cm.MajorCode

LEFT JOIN dbo.CrimeMinor cmin
    ON mm.MajorCode = cmin.MajorCode
    AND mm.MinorCode = cmin.MinorCode

LEFT JOIN dbo.CrimeMethod meth
    ON mm.MajorCode = meth.MajorCode
    AND mm.MethodCode = meth.MethodCode
```

## 5. Master and Reference Table Relationships

Several operational tables store numeric codes instead of descriptive values.

The AI Agent should use the appropriate master tables when meaningful descriptions are required.

### 5.1 Person Master Relationships

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_Personal` | ParentageTypeCode | `Relation` | RelationCode |
| `tblCADB_Personal` | NationalityCode | `Nationality` | Nation_ID |
| `tblCADB_Personal` | ReligionCode | `Religion` | ReligionCode |
| `tblCADB_Personal` | CasteCode | `Caste` | CasteCode |
| `tblCADB_Personal` | EducationCode | `Education` | EducationCode |
| `tblCADB_Personal` | OccupationCode | `Occupation` | OccupationCode |
| `tblCADB_Personal` | MaritalStatusCode | `MaritalStatus` | MaritalCode |
| `tblCADB_Personal` | PresentAddressType | `AddressType` | AddressTypeCode |
| `tblCADB_Personal` | PermanentAddressType | `AddressType` | AddressTypeCode |

### 5.2 Physical Characteristics Master Relationships

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_Physical` | GenderCode | `Gender` | GenderCode |
| `tblCADB_Physical` | ComplexionCode | `Complexion` | ComplexionCode |
| `tblCADB_Physical` | BuiltCode | `Built` | BuiltCode |
| `tblCADB_Physical` | EyeTypeCodes | `Eye` | EyeCode |
| `tblCADB_Physical` | MouthTypeCodes | `Mouth` | MouthCode |
| `tblCADB_Physical` | FaceTypeCodes | `Face` | FaceCode |
| `tblCADB_Physical` | ChinTypeCodes | `Chin` | ChinCode |
| `tblCADB_Physical` | SpeechCodes | `Speech` | SpeechCode |
| `tblCADB_Physical` | LangSpokenCodes | `LanguageDialect` | LanguageDialectCode |
| `tblCADB_Physical` | HabitTypeCodes | `Habit` | HabitCode |
| `tblCADB_Physical` | MushStyleCodes | `Moustaches` | MoustachesCode |
| `tblCADB_Physical` | MushColorCodes | `Color` | ColorCode |
| `tblCADB_Physical` | BearedStyleCodes | `Beard` | BeardCode |
| `tblCADB_Physical` | BearedColorCodes | `Color` | ColorCode |
| `tblCADB_Physical` | HairTypeCodes | `Hair` | HairCode |
| `tblCADB_Physical` | NoseTypeCodes | `Nose` | NoseCode |
| `tblCADB_Physical` | TeethTypeCodes | `Teeth` | TeethCode |
| `tblCADB_Physical` | ForeHeadTypeCodes | `ForeHead` | ForeHeadCode |
| `tblCADB_Physical` | DeformityCodes | `Deformity` | DeformityCode |
| `tblCADB_Physical` | BurnMarksCodes | `BodyPart` | BodyPartCode |
| `tblCADB_Physical` | LeucodermaCodes | `BodyPart` | BodyPartCode |
| `tblCADB_Physical` | MoleCodes | `BodyPart` | BodyPartCode |
| `tblCADB_Physical` | ScarCodes | `BodyPart` | BodyPartCode |
| `tblCADB_Physical` | TattooCodes | `BodyPart` | BodyPartCode |

Some of these columns contain multiple codes in a single field. They must not automatically be treated as ordinary single-value foreign keys.

### 5.3 Family and Association Master Relationships

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_Family` | RelationCode | `Relation` | RelationCode |
| `tblCADB_CloseRelative` | RelationCode | `Relation` | RelationCode |
| `tblCADB_Surities` | RelationCode | `Relation` | RelationCode |
| `tblCADB_StolenPropertyReceiver` | RelationCode | `Relation` | RelationCode |
| `tblCADB_Associate` | AssociateCode | `Association` | AssociationCode |

### 5.4 Crime Master Relationships

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_ModusOperandi` | CrimeMajorCodes | `CrimeMajor` | MajorCode |
| `tblCADB_ModusOperandi` | CrimeMinorCodes | `CrimeMinor` | MinorCode |
| `tblCADB_ModusOperandi` | CrimeMethodCodes | `CrimeMethod` | MethodCode |
| `tblCADB_ModusOperandi` | CrimeSpecialFeatureCodes | `CrimeSpecialFeature` | SFeatureCode |
| `tblCADB_ModusOperandi` | CrimeMotiveCodes | `CrimeMotive` | MotiveCode |
| `tblCADB_ModusOperandi` | ActualEntryCode | `EntryExit` | EntryCode |
| `tblCADB_ModusOperandi` | PropertyMajorCode | `PropertyMajor` | MajorCode |
| `tblCADB_ModusOperandi` | PropertyMinorCode | `PropertyMinor` | MinorCode |
| `tblCADB_ModusOperandi` | UtteranceCode | `Utterance` | UtteranceCode |
| `tblCADB_ModusOperandi` | ConveyanceCodes | `Conveyance` | ConveyanceCode |

For composite master keys such as `CrimeMinor`, `CrimeMethod`, and `PropertyMinor`, include the corresponding major code whenever the source provides it.

### 5.5 PCI Master Relationships

| Source Table | Source Column | Master Table | Master Column |
|---|---|---|---|
| `tblCADB_PCI` | CaseNoType | `CaseNoType` | CaseNoTypeCode |
| `tblCADB_PCI` | TimeOfCrimeCode_Pahar | `Pahar` | PaharCode |
| `tblCADB_PCI` | OccurrenceMajorCode | `OccurrenceMajor` | MajorCode |
| `tblCADB_PCI` | StatusCaseCode | `StatusCase` | StatusCode |
| `tblCADB_PCI` | StatusAccusedCode | `StatusAccused` | StatusCode |
| `tblCADB_PCI_ActSection` | SectionID | `SectionDetails` | Section_ID |

For `OccurrenceMinor`, the relationship should be checked against its composite key using `MajorCode` and `MinorCode`.

## 6. Geographic Relationships

The database uses hierarchical geographic identifiers:

1. State
2. District
3. Police Station

Their primary keys are:

| Table | Primary Key |
|---|---|
| `State` | State_Code |
| `District` | State_Code, District_Code |
| `PS` | State_Code, District_Code, PS_Code |

### 6.1 Geographic JOIN Conditions

**State:**

```sql
ON source.StateCode = s.State_Code
```

**District:**

```sql
ON source.StateCode = d.State_Code
AND source.DistrictCode = d.District_Code
```

**Police Station:**

```sql
ON source.StateCode = ps.State_Code
AND source.DistrictCode = ps.District_Code
AND source.PSCode = ps.PS_Code
```

Never join a district using only `District_Code` or a police station using only `PS_Code`.

These codes must be combined with their parent geographic identifiers.

### 6.2 Geographic Columns in Operational Tables

| Source Table | State Column | District Column | Police Station Column |
|---|---|---|---|
| `tblCADB_PCI` | FIR_State | FIR_District | FIR_PS |
| `tblCADB_Personal` | PresentStateCode | PresentDistrictCode | PresentPSCode |
| `tblCADB_Personal` | PermanentStateCode | PermanentDistrictCode | PermanentPSCode |
| `tblCADB_Personal` | BC_StateCode | BC_DistrictCode | BC_PSCode |
| `tblCADB_Personal` | DossierStateCode | DossierDistrictCode | DossierPSCode |
| `tblCADB_Personal` | TakenStateCode | TakenDistrictCode | TakenPSCode |
| `tblCADB_CriminalHistory` | OfficerStateCode | OfficerDistrictCode | OfficerPSCode |

## 7. Important Composite Key Relationships

The SQL Agent must pay special attention to composite keys.

| Table | Composite Primary Key |
|---|---|
| `tblCADB_PCI` | PID, SNo |
| `tblCADB_PCI_ActSection` | PID, PCI_SNo, SNo |
| `tblCADB_PCI_MajorMinorHead` | PID, PCI_SNo, SNo |
| `tblCADB_Family` | PID, SNo |
| `tblCADB_CloseRelative` | PID, SNo |
| `tblCADB_Friend` | PID, SNo |
| `tblCADB_Associate` | PID, SNo |
| `tblCADB_Surities` | PID, SNo |
| `tblCADB_PreventiveAction` | PID, SNo |
| `tblCADB_StolenPropertyReceiver` | PID, SNo |

When joining PCI detail tables, always use both `PID` and the corresponding PCI serial number.

When joining person-detail tables, use `PID` to associate records with the person.

## 8. Important JOIN and Query Generation Rules

The SQL Agent must follow these rules:

1. Use `tblCADB_Personal` as the central person table when the query requires person details.
2. Use `PID` to connect person-related tables.
3. Use both `PID` and `SNo` when connecting PCI records to their detail tables.
4. Use the full composite key of master tables where applicable.
5. Use master/reference tables when the user requests readable names instead of numeric codes.
6. Use the correct geographic hierarchy for State, District, and Police Station.
7. Do not join tables using similarly named columns without checking their documented relationships.
8. Avoid unnecessary JOIN operations.
9. Use `LEFT JOIN` when records should be retained even if optional related information is missing.
10. Use `INNER JOIN` when matching records are required.
11. Do not join multiple one-to-many tables directly without considering row multiplication.
12. Do not use excluded tables.
13. Do not invent missing relationships.

## 9. Multiple One-to-Many JOIN Warning

A person can have multiple records in tables such as:

- `tblCADB_PCI`
- `tblCADB_Family`
- `tblCADB_Friend`
- `tblCADB_Associate`

Joining several of these tables directly can multiply result rows.

For example, a person with three PCI records and four family records can produce twelve rows when both detail tables are joined directly.

The SQL Agent should use aggregation, separate subqueries, CTEs, or `EXISTS` where appropriate.

## 10. Multi-Entity Query Example

User question:

"Find persons who have theft cases and show their names, gender, and FIR details."

Relevant tables:

- `tblCADB_Personal`
- `tblCADB_Physical`
- `tblCADB_PCI`
- `tblCADB_PCI_MajorMinorHead`
- `CrimeMajor`

The SQL Agent must identify the appropriate crime classification and join keys before generating the query.

Illustrative JOIN structure:

```sql
SELECT
    p.PID,
    p.FullName,
    g.GenderName,
    pci.FIR_No,
    pci.FIR_Date,
    cm.MajorDetail
FROM dbo.tblCADB_Personal p
INNER JOIN dbo.tblCADB_PCI pci
    ON p.PID = pci.PID
LEFT JOIN dbo.tblCADB_Physical ph
    ON p.PID = ph.PID
LEFT JOIN dbo.Gender g
    ON ph.GenderCode = g.GenderCode
INNER JOIN dbo.tblCADB_PCI_MajorMinorHead mm
    ON pci.PID = mm.PID
    AND pci.SNo = mm.PCI_SNo
INNER JOIN dbo.CrimeMajor cm
    ON mm.MajorCode = cm.MajorCode;
```

**Important:** The above demonstrates the relationship structure. A production query must also apply the correct theft classification and any required business rules.

## 11. Excluded Tables

The relationships documented here apply only to the permitted tables.

All tables explicitly listed in Section 7 of `02-entities.md` are excluded.

The SQL Agent must never use an excluded table as a source or JOIN target.

## 12. Related Documentation

- `01-overview.md` — Overall database understanding.
- `02-entities.md` — Database entities and table purposes.
- `04-business-rules.md` — Business logic and domain rules.
- `05-data-dictionary.md` — Column-level descriptions.

---

**Document:** 03 — Database Relationships  
**Database:** `DB_ICDS_CrimeKundli`  
**Schema:** `dbo`  
**Sources:** Supplied SQL schema and `dataset details.xlsx`  
**Relationship Status:** Based on primary-key definitions and documented column mappings; foreign-key constraints are not declared in the supplied schema.
