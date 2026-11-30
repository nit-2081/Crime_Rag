# 02 — Database Entities

## 1. Purpose

This document describes the major entities in `DB_ICDS_CrimeKundli`, their corresponding tables, and their available data.

It helps the Knowledge Retrieval Agent and SQL Agent understand:

- Which tables represent particular entities.
- Which tables contain the requested information.
- How much data is available in each table.
- Which columns contain useful information.
- Which master/reference tables are associated with particular columns.

**Database:** `DB_ICDS_CrimeKundli`  
**Schema:** `dbo`  
**Database Type:** Microsoft SQL Server

## 2. Entity Classification

### 2.1 Person Information

**Primary table:** `tblCADB_Personal`

Stores personal identity, demographic information, names, aliases, parentage, and other personal details.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Personal` |
| Records | 13,362 |
| Primary identifier | PID |
| Purpose | Store person-related information |

Important columns:
- `PID`
- `FirstName`
- `MiddleName`
- `LastName`
- `FullName`
- `Alias1`
- `Alias2`
- `Parentage`
- `ParentageTypeCode`

Additional person-related information is available in `tblCADB_Physical` and other person-associated tables.

### 2.2 Physical and Demographic Characteristics

**Primary table:** `tblCADB_Physical`

Stores physical characteristics and descriptive information about individuals.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Physical` |
| Records | 13,364 |
| Primary identifier | PID |
| Purpose | Store physical characteristics |

Important columns:
- `PID`
- `GenderCode`
- `HeightInCM`
- `ComplexionCode`
- `BuiltCode`
- `EyeTypeCodes`
- `MouthTypeCodes`
- `FaceTypeCodes`
- `ChinTypeCodes`
- `SpeechCodes`

Master/reference tables include:
- `Gender`
- `Complexion`
- `Built`
- `Eye`
- `Mouth`
- `Face`
- `Chin`
- `Speech`

### 2.3 Crime and Case Information

**Primary table:** `tblCADB_PCI`

Stores previous case involvement and crime-related information associated with persons.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_PCI` |
| Records | 58,590 |
| Identifiers | PID, SNo |
| Purpose | Store person-related crime and case records |

Important columns:
- `PID`
- `SNo`
- `CaseNoType`
- `FIR_No`
- `FIR_Date`
- `FIR_Year`
- `FIR_State`
- `FIR_District`
- `FIR_PS`
- `PCN`

Associated reference tables:
- `CaseNoType`
- `State`
- `District`
- `PS`

### 2.4 Crime Act and Section Information

**Primary table:** `tblCADB_PCI_ActSection`

Stores act and section details associated with crime/case records.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_PCI_ActSection` |
| Records | 65,855 |
| Identifiers | PID, PCI_SNo, SNo |
| Purpose | Store acts and sections associated with PCI records |

Important columns:
- `PID`
- `PCI_SNo`
- `SNo`
- `SectionID`
- `ActName`
- `UnderSection`

Associated reference table:
- `SectionDetails` through `SectionID` and `Section_ID`.

### 2.5 Crime Major and Minor Classification

**Primary table:** `tblCADB_PCI_MajorMinorHead`

Stores major crime categories, minor crime categories, and crime methods associated with PCI records.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_PCI_MajorMinorHead` |
| Records | 27,913 |
| Identifiers | PID, PCI_SNo, SNo |
| Purpose | Store crime classification information |

Important columns:
- `PID`
- `PCI_SNo`
- `SNo`
- `MajorCode`
- `MinorCode`
- `MethodCode`

Associated reference tables:
- `CrimeMajor`
- `CrimeMinor`
- `CrimeMethod`

### 2.6 Criminal History

**Primary table:** `tblCADB_CriminalHistory`

Stores criminal history and interrogation-related information.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_CriminalHistory` |
| Records | 13,363 |
| Identifier | PID |
| Purpose | Store criminal history information |

Important columns:
- `PID`
- `InterogationDate`
- `OfficerName`
- `OfficerRankCode`
- `OfficerPISNo`
- `OfficerStateCode`
- `OfficerDistrictCode`
- `OfficerPSCode`
- `OfficerPSName`
- `Document`

Associated reference tables:
- `Rank`
- `State`
- `District`
- `PS`

### 2.7 Modus Operandi

**Primary table:** `tblCADB_ModusOperandi`

Stores information about criminal methods, motives, characteristics, and crime patterns.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_ModusOperandi` |
| Records | 13,353 |
| Identifier | PID |
| Purpose | Store modus operandi information |

Important columns:
- `PID`
- `CrimeMajorCodes`
- `CrimeMinorCodes`
- `CrimeMethodCodes`
- `CrimeSpecialFeatureCodes`
- `CrimeMotiveCodes`
- `ActualEntryCode`
- `ActualRetreatCode`
- `TimeOfCrimeCode`
- `TypeOfImplement`

Associated reference tables:
- `CrimeMajor`
- `CrimeMinor`
- `CrimeMethod`
- `CrimeSpecialFeature`
- `CrimeMotive`
- `EntryExit`

Some columns contain multiple codes in a single value. Their encoding and interpretation must be considered when generating SQL.

### 2.8 Family Information

**Primary table:** `tblCADB_Family`

Stores family member information associated with a person.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Family` |
| Records | 52,095 |
| Identifiers | PID, SNo |
| Purpose | Store family member information |

Important columns:
- `PID`
- `SNo`
- `FullName`
- `Parentage`
- `RelationCode`
- `Address`
- `MobileNo`
- `IMEINo`
- `ContactDetails`
- `Aadhar`

Associated reference table:
- `Relation`

### 2.9 Close Relative Information

**Primary table:** `tblCADB_CloseRelative`

Stores close-relative information associated with a person.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_CloseRelative` |
| Records | 21,485 |
| Identifiers | PID, SNo |
| Purpose | Store close-relative information |

Important columns:
- `PID`
- `SNo`
- `FullName`
- `Parentage`
- `RelationCode`
- `Address`

Associated reference table:
- `Relation`

### 2.10 Friend Information

**Primary table:** `tblCADB_Friend`

Stores friend and associated contact information.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Friend` |
| Records | 19,553 |
| Identifiers | PID, SNo |
| Purpose | Store friend information |

Important columns:
- `PID`
- `SNo`
- `FullName`
- `Parentage`
- `VisitorID`
- `Address`
- `MobileNo`
- `IMEINo`
- `ContactDetails`
- `Aadhar`

### 2.11 Associate Information

**Primary table:** `tblCADB_Associate`

Stores information about associates connected with a person.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Associate` |
| Records | 24,384 |
| Identifiers | PID, SNo |
| Purpose | Store associate information |

Important columns:
- `PID`
- `SNo`
- `PrisonID`
- `FullName`
- `Parentage`
- `AssociateCode`
- `Address`
- `MobileNo`
- `IMEINo`
- `ContactDetails`

Associated reference table:
- `Association`

### 2.12 Surety Information

**Primary table:** `tblCADB_Surities`

Stores information about sureties associated with persons.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_Surities` |
| Records | 14,396 |
| Identifiers | PID, SNo |
| Purpose | Store surety information |

Important columns:
- `PID`
- `SNo`
- `FullName`
- `Parentage`
- `RelationCode`
- `Address`

Associated reference table:
- `Relation`

### 2.13 Preventive Action

**Primary table:** `tblCADB_PreventiveAction`

Stores preventive actions associated with persons.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_PreventiveAction` |
| Records | 972 |
| Identifiers | PID, SNo |
| Purpose | Store preventive action information |

Important columns:
- `PID`
- `SNo`
- `ActionDate`
- `ActionTaken`
- `CreatedBy`
- `CDateTime`

### 2.14 Stolen Property Receiver

**Primary table:** `tblCADB_StolenPropertyReceiver`

Stores information about persons identified as receivers of stolen property.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_StolenPropertyReceiver` |
| Records | 5,863 |
| Identifiers | PID, SNo |
| Purpose | Store stolen-property receiver information |

Important columns:
- `PID`
- `SNo`
- `FullName`
- `Parentage`
- `RelationCode`
- `Address`

Associated reference table:
- `Relation`

### 2.15 Dossier Record Status

**Primary table:** `tblCADB_DossierRecordStatus`

Stores completion/status indicators for different sections of a person's dossier.

| Property | Value |
|---|---|
| Table | `dbo.tblCADB_DossierRecordStatus` |
| Records | 13,364 |
| Identifier | PID |
| Purpose | Track dossier section status |

Important columns:
- `PID`
- `Personal`
- `Physical`
- `PriviousCaseInvolvement`
- `ModusOperandi`
- `CriminalHistory`
- `Family`
- `CloseRelative`
- `Friend`
- `Associate`

The status values should be interpreted using the actual application/business rules rather than assuming their meanings.

## 3. Core Table Summary

| Entity | Table | Records |
|---|---|---:|
| Person | `tblCADB_Personal` | 13,362 |
| Physical | `tblCADB_Physical` | 13,364 |
| Crime/Case | `tblCADB_PCI` | 58,590 |
| Act/Section | `tblCADB_PCI_ActSection` | 65,855 |
| Crime Classification | `tblCADB_PCI_MajorMinorHead` | 27,913 |
| Criminal History | `tblCADB_CriminalHistory` | 13,363 |
| Modus Operandi | `tblCADB_ModusOperandi` | 13,353 |
| Family | `tblCADB_Family` | 52,095 |
| Close Relative | `tblCADB_CloseRelative` | 21,485 |
| Friend | `tblCADB_Friend` | 19,553 |
| Associate | `tblCADB_Associate` | 24,384 |
| Sureties | `tblCADB_Surities` | 14,396 |
| Preventive Action | `tblCADB_PreventiveAction` | 972 |
| Stolen Property Receiver | `tblCADB_StolenPropertyReceiver` | 5,863 |
| Dossier Status | `tblCADB_DossierRecordStatus` | 13,364 |

**Note:** These are row counts from the supplied Excel dataset report, not live counts guaranteed to remain unchanged.

## 4. Identifier Guidelines

The following identifiers are important when understanding the database:

| Identifier | Usage |
|---|---|
| PID | Person identifier appearing across multiple person-related tables. |
| SNo | Serial/detail identifier used in multiple tables. |
| PCI_SNo | PCI record serial identifier used in associated detail tables. |
| SectionID | Identifier associated with the section reference table. |
| GenderCode | Code associated with the Gender master table. |
| RelationCode | Code associated with the Relation master table. |

Do not assume that matching column names alone prove a valid relationship. Consult `03-relationships.md` before constructing JOIN operations.

## 5. Master and Reference Tables

The Excel documentation identifies several master/reference tables.

| Reference Table | Used For |
|---|---|
| `Gender` | Gender descriptions |
| `Relation` | Relationship descriptions |
| `Association` | Associate classifications |
| `Rank` | Officer rank descriptions |
| `State` | State descriptions |
| `District` | District descriptions |
| `PS` | Police station descriptions |
| `CrimeMajor` | Major crime classifications |
| `CrimeMinor` | Minor crime classifications |
| `CrimeMethod` | Crime methods |
| `CrimeMotive` | Crime motives |
| `CrimeSpecialFeature` | Special crime features |
| `EntryExit` | Entry/exit classifications |
| `CaseNoType` | Case number type |
| `SectionDetails` | Section descriptions |

The actual referenced column names are documented in the Excel dataset details and should be used when building joins.

## 6. Data Quality and NULL Handling

The dataset report includes:
- TotalRows
- HasDataCount
- NullCount
- NullPercentage
- ExampleValue
- MasterTable

The SQL Agent should consider these details when generating queries.

Examples:

1. `tblCADB_Personal.MiddleName` has a high NULL percentage.
2. `tblCADB_Family.MobileNo` has approximately 92.93% NULL values.
3. `tblCADB_Associate.IMEINo` has 100% NULL values in the supplied snapshot.
4. `tblCADB_PCI.FIR_Date` has approximately 34.51% NULL values.

The presence of NULL values should be considered when applying filters, aggregations, and result interpretation.

## 7. Excluded Tables

The following tables are explicitly excluded from the chatbot's knowledge retrieval and SQL generation.

### 7.1 AFIS and Related Tables

- `tblAFIS_CaseDetail`
- `tblAFIS_ConvictionDetail`
- `tblAFIS_Demographic`
- `tblAFIS_Demographic_Latent`
- `tblAFIS_Demographic_Log`
- `tblAFIS_Fingerprint`
- `tblAFIS_LatentDemographic`
- `tblAFIS_PINRecord`
- `tblAFPIS_Verifier`

### 7.2 Other Excluded Tables

- `tblCCTNS_Form3_Log`
- `tblCCTNS_Form6_Log`
- `tblDe_Duplicate`
- `tblDemographic`
- `tblDeporteeDetail`
- `tblFeature_Face`
- `tblFeature_FootFinger`
- `tblFeature_FootPalm`
- `tblFeature_IRIS`
- `tblFeature_Latent`
- `tblFeature_LatentFinger`
- `tblFeature_LatentPalm`
- `tblFeature_Palm`
- `tblFeature_Plain`
- `tblFeature_Rolled`
- `tblFeature_Voice`
- `tblfileupload`
- `tblICDS_MatcherStatus`
- `tblICDSRecord`
- `tblIncompleteRecords`
- `tblInterAfis`
- `tblLatentDetail`
- `tblMakerChecker`
- `tblMakerChecker_Log`
- `tblMatched_CIN_ByExpert`
- `tblMatchingQueue`
- `tblMaxResult`
- `tblName_LatentFinger`
- `tblName_LatentPalm`
- `tblNCRB_NIST`
- `tblPersonalFileLog`
- `tblPINRecord`
- `tblPINRecord_Location`
- `tblPINRecord_UpdatePID`
- `tblPrints_Face`
- `tblPrints_FootFinger`
- `tblPrints_FootPalm`
- `tblPrints_FrontFace`
- `tblPrints_IRIS`
- `tblPrints_LatentFinger`
- `tblPrints_LatentPalm`
- `tblPrints_Palm`
- `tblPrints_Photo`
- `tblPrints_Plain`
- `tblPrints_Rolled`
- `tblPrints_Slap`
- `tblPrints_Update`
- `tblPrints_UpdateLog`
- `tblPrints_Voice`
- `tblPrints_VoiceByte`
- `tblPrints_WrittingDocument`
- `tblProclaimedDetail`
- `tblReason_Finger`
- `tblReason_FootFinger`
- `tblReason_FootPalm`
- `tblReason_IRIS`
- `tblReason_Palm`
- `tblReason_Plain`
- `tblReason_Rolled`
- `tblReceivedNIST`
- `tblRQT_Details`
- `tblSaved_Report`
- `tblSaved_Report_Result`
- `tblTemplate_AddToDeDuplicate`
- `tblTemplate_Face`
- `tblTemplate_FootFinger`
- `tblTemplate_FootPalm`
- `tblTemplate_IRIS`
- `tblTemplate_LatentFinger`
- `tblTemplate_LatentPalm`
- `tblTemplate_Palm`
- `tblTemplate_Plain`
- `tblTemplate_Rolled`
- `tblTemplate_Voice`
- `tblTemplateFull`
- `tblTemplateFull_Bkp`
- `tblTemplateFull_Foot`
- `tblTemplateFull_IrisVoice`
- `tblTracedPINDetails`
- `tblUndeadbodyDetail`
- `tblUpdate_Images_Log`
- `tblUpdateCIN_MatchByExpert`
- `tblUserDetails`
- `tblUserEvent_Logs`
- `tblUserLogin_2FA`
- `tblUserLogin_Logs`
- `tblUserLogin_Role`
- `tblVerifier`
- `tblVerifier_Old`
- `tblVerifierFace`
- `tblVerifierIRIS`
- `tblVerifierVoice`
- `tblVResult_District`
- `tblVResult_RQT`
- `tblVResult_SCRB`
- `tblWarp_Template`
- `tblWeb_Finger`
- `tblXpertEye_Enrollment`
- `Teeth`
- `UserType`
- `Utterance`

### 7.3 Exclusion Rules

1. The above tables must never be selected for SQL generation.
2. The Knowledge Retrieval Agent must not recommend these tables.
3. Do not use excluded tables as JOIN targets.
4. If a user's question can only be answered using excluded tables, explain the limitation rather than generating SQL against them.
5. These exclusions override the original database schema documentation.

## 8. Instructions for AI Agents

When selecting tables for a query:

1. Identify the requested entity.
2. Select tables from the documented, non-excluded entity list.
3. Identify the required columns.
4. Check the data availability and NULL percentages where relevant.
5. Identify reference tables for coded values.
6. Consult `03-relationships.md` before generating JOIN operations.
7. Avoid unnecessary joins.
8. Do not use excluded tables.
9. Do not invent columns, table relationships, or business rules.
10. Ask for clarification when the requested information cannot be reliably mapped to the documented schema.

## 9. Related Documentation

- `01-overview.md` — Overall database understanding.
- `03-relationships.md` — Table relationships and JOIN conditions.
- `04-business-rules.md` — Business logic and domain rules.
- `05-data-dictionary.md` — Column-level definitions and meanings.

---

**Document:** 02 — Database Entities  
**Database:** `DB_ICDS_CrimeKundli`  
**Source:** Supplied SQL schema and `dataset details.xlsx`  
**Status:** Updated using dataset details and user-defined table exclusions.
