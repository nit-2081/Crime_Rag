# 05 — Database Data Dictionary

## 1. Purpose

This document describes the database tables and columns used by the CrimeKundli chatbot.

It provides the AI agents with information about:

- Table and column names.
- Column purposes and data categories.
- Primary keys.
- Available and missing data.
- Master/reference table mappings.
- Important column interpretation notes.

The SQL schema is the authority for physical column names, SQL data types, and primary keys. The dataset details report provides row counts, populated counts, NULL counts, NULL percentages, example values, and master-table mappings.

The AI agents must use these sources instead of guessing database metadata.

## 2. Database Information

| Property | Value |
|---|---|
| Database | `DB_ICDS_CrimeKundli` |
| Database engine | Microsoft SQL Server |
| Schema | `dbo` |
| Main person table | `tblCADB_Personal` |
| Main case-involvement table | `tblCADB_PCI` |
| Person identifier | `PID` |

## 3. Core Table Overview

The following tables are included in the chatbot's supported database scope.

| Table | Row Count | Primary Key |
|---|---:|---|
| `tblCADB_Personal` | 13,362 | PID |
| `tblCADB_Physical` | 13,364 | PID |
| `tblCADB_PCI` | 58,590 | PID, SNo |
| `tblCADB_PCI_ActSection` | 65,855 | PID, PCI_SNo, SNo |
| `tblCADB_PCI_MajorMinorHead` | 27,913 | PID, PCI_SNo, SNo |
| `tblCADB_CriminalHistory` | 13,363 | PID |
| `tblCADB_ModusOperandi` | 13,353 | PID |
| `tblCADB_Family` | 52,095 | PID, SNo |
| `tblCADB_CloseRelative` | 21,485 | PID, SNo |
| `tblCADB_Friend` | 19,553 | PID, SNo |
| `tblCADB_Associate` | 24,384 | PID, SNo |
| `tblCADB_Surities` | 14,396 | PID, SNo |
| `tblCADB_PreventiveAction` | 972 | PID, SNo |
| `tblCADB_StolenPropertyReceiver` | 5,863 | PID, SNo |
| `tblCADB_DossierRecordStatus` | 13,364 | PID |

*Row counts are from the supplied dataset report and should be treated as a snapshot, not permanent values.*

## 4. Table and Column Dictionary

### 4.1 `tblCADB_Personal`

**Purpose:** Stores the main personal and identity information associated with a person.

**Primary key:** `PID`

| Column | Description / Category |
|---|---|
| PID | Unique person identifier |
| FirstName | First name |
| MiddleName | Middle name |
| LastName | Last name |
| FullName | Full name |
| Alias1 | First alias |
| Alias2 | Second alias |
| ParentageTypeCode | Parentage relationship type code |
| Parentage | Parent or guardian name |
| ParentageAlias1 | First parentage alias |
| ParentageAlias2 | Second parentage alias |
| BirthDate | Date of birth |
| Age | Stored age |
| BirthYear | Year of birth |
| NationalityCode | Nationality reference code |
| ReligionCode | Religion reference code |
| CasteCode | Caste reference code |
| EducationCode | Education reference code |
| OccupationCode | Occupation reference code |
| MaritalStatusCode | Marital status reference code |
| Aadhar | Identity document information |
| VoterID | Voter identification information |
| DrivingLicence | Driving licence information |
| Passport | Passport information |
| PAN | PAN information |
| OtherIDProof | Other identity proof |
| BankName | Bank name |
| BankAccount | Bank account information |
| PrisonerNo | Prisoner number |
| MobileNo | Mobile number |
| IMEINo | IMEI information |
| ContactDetails | Contact information |
| EMail | Email address |
| Facebook | Facebook information |
| SocialMediaID | Social media identifier |
| PresentAddressType | Present address type code |
| PresentAddress | Present address |
| PresentVillage | Present village |
| PresentCountryCode | Present country code |
| PresentStateCode | Present state code |
| PresentDistrictCode | Present district code |
| PresentPSCode | Present police station code |
| PresentPINcode | Present postal code |
| Same_PresentPermanent | Indicates whether present and permanent addresses are the same |
| PermanentAddressType | Permanent address type code |
| PermanentAddress | Permanent address |
| PermanentVillage | Permanent village |
| PermanentCountryCode | Permanent country code |
| PermanentStateCode | Permanent state code |
| PermanentDistrictCode | Permanent district code |
| PermanentPSCode | Permanent police station code |
| PermanentPINCode | Permanent postal code |
| IsBC | Indicates whether the person is marked as a BC |
| BC_StateCode | BC-related state code |
| BC_DistrictCode | BC-related district code |
| BC_PSCode | BC-related police station code |
| BC_DeclaredDate | BC declaration date |
| BC_CategoryCode | BC category reference code |
| HistorySheetNo | History sheet number |
| BC_StatusCode | BC status reference code |
| OtherPIN | Other PIN information |
| CriminalTypeCode | Criminal type reference code |
| IsIdentified | Identification indicator |
| DossierDate | Dossier date |
| DossierNo | Dossier number |
| DossierStateCode | Dossier state code |
| DossierDistrictCode | Dossier district code |
| DossierPSCode | Dossier police station code |
| TakenName | Name of the person who took the record |
| TakenRankCode | Rank reference code |
| TakenPIS | PIS information |
| TakenStateCode | State code associated with the taken record |
| TakenDistrictCode | District code associated with the taken record |
| TakenPSCode | Police station code associated with the taken record |
| HenryCode | Henry classification code |
| Barcode | Barcode information |
| PersonalFileNo | Personal file number |
| Remark | Remarks |
| Code_FullName | Encoded full-name value |
| Code_Alias | Encoded alias value |
| Code_Parentage | Encoded parentage value |
| Code_ParentageAlias | Encoded parentage alias value |
| CreatedBy | Record creator identifier |
| CDateTime | Record creation date/time |
| CreateIP | Creation IP address |
| UpdateRemark | Update remarks |
| UpdatedBy | Record updater identifier |
| UDateTime | Record update date/time |
| UpdateIP | Update IP address |
| UpdatedColumns | Updated-column information |
| TakenPostingCode | Posting reference code |
| BC_Comment | BC-related comment |

**Dataset availability:** 13,362 records.

Important observations from the dataset report:

- `PID`, `FirstName`, and `FullName` are populated for all reported records.
- `BirthDate` is populated for only 724 records.
- `Age` and `BirthYear` are populated for 13,270 records each.
- `MobileNo` is populated for 2,993 records.
- `PresentAddress` is populated for 13,361 records.
- `OtherIDProof`, `IMEINo`, `SocialMediaID`, and `Barcode` have no populated values in the supplied report.

**Master mappings:**

| Column | Master Table | Master Column |
|---|---|---|
| NationalityCode | Nationality | Nation_ID |
| ReligionCode | Religion | ReligionCode |
| CasteCode | Caste | CasteCode |
| EducationCode | Education | EducationCode |
| OccupationCode | Occupation | OccupationCode |
| MaritalStatusCode | MaritalStatus | MaritalCode |
| PresentAddressType | AddressType | AddressTypeCode |
| PermanentAddressType | AddressType | AddressTypeCode |
| BC_CategoryCode | BCCategory | BCCategoryCode |
| BC_StatusCode | BCStatus | BCStatusCode |
| CriminalTypeCode | CriminalType | CriminalTypeCode |
| TakenRankCode | Rank | Rank_Code |
| TakenPostingCode | Posting | PostingCode |

Geographical mappings are described in `03-relationships.md`. Country-code mappings to `Nationality` are documented in the supplied dataset report but should be validated semantically before being treated as confirmed.

### 4.2 `tblCADB_Physical`

**Purpose:** Stores physical identification and description information.

**Primary key:** `PID`

| Column | Description / Category |
|---|---|
| PID | Person identifier |
| GenderCode | Gender reference code |
| HeightInCM | Height in centimetres |
| ComplexionCode | Complexion reference code |
| BuiltCode | Physical build reference code |
| EyeTypeCodes | Eye type code information |
| MouthTypeCodes | Mouth type code information |
| FaceTypeCodes | Face type code information |
| ChinTypeCodes | Chin type code information |
| SpeechCodes | Speech code information |
| LangSpokenCodes | Language/dialect code information |
| HabitTypeCodes | Habit code information |
| MushStyleCodes | Moustache style code information |
| MushColorCodes | Moustache colour code information |
| BearedStyleCodes | Beard style code information |
| BearedColorCodes | Beard colour code information |
| HairTypeCodes | Hair type code information |
| NoseTypeCodes | Nose type code information |
| TeethTypeCodes | Teeth type code information; excluded master data must not be queried |
| ForeHeadTypeCodes | Forehead type code information |
| DeformityCodes | Deformity code information |
| BurnMarksCodes | Burn mark code information |
| LeucodermaCodes | Leucoderma code information |
| MoleCodes | Mole code information |
| ScarCodes | Scar code information |
| TattooCodes | Tattoo code information |
| Remark | Remarks |
| CreatedBy | Record creator |
| CDateTime | Creation date/time |
| CreateIP | Creation IP |
| UpdateRemark | Update remarks |
| UpdatedBy | Record updater |
| UDateTime | Update date/time |
| UpdateIP | Update IP |
| UpdatedColumns | Updated-column information |

**Master mappings:** Gender, Complexion, Built, Eye, Mouth, Face, Chin, Speech, LanguageDialect, Habit, Moustaches, Color, Beard, Hair, Nose, ForeHead, Deformity, and BodyPart.

Columns ending in `Codes` may contain multiple values. Do not assume a single-code equality join.

### 4.3 `tblCADB_PCI`

**Purpose:** Stores a person's previous case involvement records and FIR-related information.

**Primary key:** `(PID, SNo)`

| Column | Description / Category |
|---|---|
| PID | Person identifier |
| SNo | Case-involvement sequence number |
| CaseNoType | Case number type code |
| FIR_No | FIR number |
| FIR_Date | FIR date |
| FIR_Year | FIR year |
| FIR_State | FIR state code |
| FIR_District | FIR district code |
| FIR_PS | FIR police station code |
| PCN | PCN information |
| CrimeFromTime | Crime start time |
| CrimeToTime | Crime end time |
| TimeOfCrimeCode_Pahar | Time-of-crime Pahar code |
| ArrestDate | Arrest date |
| ArrestTime | Arrest time |
| OccurrenceMajorCode | Major occurrence code |
| OccurrenceMinorCode | Minor occurrence code |
| StatusCaseCode | Case status code |
| StatusAccusedCode | Accused status code |
| StatusDate | Status date |
| CrimeSpecialFeatureCodes | Crime special-feature codes |
| CrimeMotiveCodes | Crime motive codes |
| Remark | Remarks |
| CreatedBy | Record creator |
| CDateTime | Creation date/time |
| CreateIP | Creation IP |
| UpdateRemark | Update remarks |
| UpdatedBy | Record updater |
| UDateTime | Update date/time |
| UpdateIP | Update IP |
| UpdatedColumns | Updated-column information |
| Other_PS | Other police station information |

**Master mappings:** CaseNoType, State, District, PS, Pahar, OccurrenceMajor, OccurrenceMinor, StatusCase, StatusAccused, CrimeSpecialFeature, and CrimeMotive.

### 4.4 `tblCADB_PCI_ActSection`

**Purpose:** Stores act and section details associated with a PCI record.

**Primary key:** `(PID, PCI_SNo, SNo)`

Important columns:

- `PID`
- `PCI_SNo`
- `SNo`
- `SectionID`
- `ActName`
- `UnderSection`

Use `PID` and `PCI_SNo` to identify the parent PCI record. `SectionID` maps to `SectionDetails.Section_ID`.

### 4.5 `tblCADB_PCI_MajorMinorHead`

**Purpose:** Stores major/minor crime classification details associated with a PCI record.

**Primary key:** `(PID, PCI_SNo, SNo)`

Important columns:

- `PID`
- `PCI_SNo`
- `SNo`
- `MajorCode`
- `MinorCode`
- `MethodCode`

Master mappings:

- `MajorCode` → `CrimeMajor.MajorCode`
- `MinorCode` → `CrimeMinor`, using `MajorCode` and `MinorCode`
- `MethodCode` → `CrimeMethod`, using `MajorCode` and `MethodCode`

### 4.6 `tblCADB_CriminalHistory`

**Purpose:** Stores criminal-history-related information.

**Primary key:** `PID`

Important column groups include:

- Person identifier: `PID`
- Officer information: `OfficerName`, `OfficerRankCode`, `OfficerStateCode`, `OfficerDistrictCode`, `OfficerPSCode`
- Interrogation information: `InterogationDate`
- Remarks and record audit information.

Officer geographical mappings use State, District, and PS. The full composite geographical keys must be used.

### 4.7 `tblCADB_ModusOperandi`

**Purpose:** Stores modus-operandi information associated with a person.

**Primary key:** `PID`

Important column groups include:

- Crime classification: `CrimeMajorCodes`, `CrimeMinorCodes`, `CrimeMethodCodes`
- Crime characteristics: `CrimeSpecialFeatureCodes`, `CrimeMotiveCodes`
- Entry and retreat information: `ActualEntryCode`, `ActualRetreatCode`
- Property classification: `PropertyMajorCode`, `PropertyMinorCode`
- Other information: `TypeOfImplement`, `PlaceMajorCode`, `PlaceMinorCode`, `MOSkillsCode`, `TaleMarks`, `Weakness`, `DialectUsedCodes`, `ConveyanceCodes`, `SmokingInfo`, `AdvocateInfo`, `WeakPoint`, `OverInterogation`, `VisitedAddress`, `Habit`, `AreaOfOperation`, and `Remark`
- Record audit columns.

Some fields contain multiple codes in a single value. Their format must be validated before filtering or joining them to master tables.

### 4.8 `tblCADB_Family`

**Purpose:** Stores family-member records associated with a person.

**Primary key:** `(PID, SNo)`

Important columns:

- `PID`
- `SNo`
- `FullName`
- `RelationCode`
- `Age`
- `Address`
- `MobileNo`
- Record audit columns.

`RelationCode` maps to `Relation.RelationCode`.

### 4.9 `tblCADB_CloseRelative`

**Purpose:** Stores close-relative records associated with a person.

**Primary key:** `(PID, SNo)`

Important columns:

- `PID`
- `SNo`
- `FullName`
- `RelationCode`
- `Age`
- `Address`
- `MobileNo`
- Record audit columns.

`RelationCode` maps to `Relation.RelationCode`.

### 4.10 `tblCADB_Friend`

**Purpose:** Stores friend information associated with a person.

**Primary key:** `(PID, SNo)`

Important columns:

- `PID`
- `SNo`
- `FullName`
- `Age`
- `Address`
- `MobileNo`
- Record audit columns.

### 4.11 `tblCADB_Associate`

**Purpose:** Stores associate information associated with a person.

**Primary key:** `(PID, SNo)`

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
- `Aadhar`
- `VoterID`
- `DrivingLicence`
- `Passport`
- `InsurencePolicy`
- `PAN`
- `OtherIDProof`
- `BankName`
- `BankAccount`
- `EMail`
- `Facebook`
- `SocialMediaID`
- Record audit columns.

`AssociateCode` maps to `Association.AssociationCode`.

### 4.12 `tblCADB_Surities`

**Purpose:** Stores surety information associated with a person.

**Primary key:** `(PID, SNo)`

Important columns include:

- `PID`
- `SNo`
- `FullName`
- `RelationCode`
- Address and contact information
- Record audit columns.

`RelationCode` maps to `Relation.RelationCode`.

### 4.13 `tblCADB_PreventiveAction`

**Purpose:** Stores preventive-action information associated with a person.

**Primary key:** `(PID, SNo)`

Important columns include:

- `PID`
- `SNo`
- Preventive-action details
- Action date and reference information
- Record audit columns.

Use the actual SQL schema to retrieve exact column names and data types. Do not invent a preventive-action category or status meaning.

### 4.14 `tblCADB_StolenPropertyReceiver`

**Purpose:** Stores information about persons associated with receiving stolen property.

**Primary key:** `(PID, SNo)`

Important columns include:

- `PID`
- `SNo`
- Person/name information
- `RelationCode`
- Address and contact information
- Record audit columns.

Use the actual SQL schema for the complete column list. `RelationCode`, where present, maps to `Relation.RelationCode`.

### 4.15 `tblCADB_DossierRecordStatus`

**Purpose:** Stores dossier-record status information associated with a person.

**Primary key:** `PID`

Important columns include:

- `PID`
- Dossier record status information
- Record audit information.

The exact status-column names and meanings must be taken from the SQL schema and verified against the corresponding data. Do not assume the meaning of individual status codes.

## 5. Master and Reference Tables

The following reference tables are used by the supported core tables.

| Master Table | Important Code Column | Description Column |
|---|---|---|
| Gender | GenderCode | GenderName |
| Relation | RelationCode | RelationName |
| Association | AssociationCode | AssociationName |
| Nationality | Nation_ID | Nation_Name |
| Religion | ReligionCode | ReligionName |
| Caste | CasteCode | CasteName |
| Education | EducationCode | EducationName |
| Occupation | OccupationCode | OccupationName |
| MaritalStatus | MaritalCode | MaritalName |
| AddressType | AddressTypeCode | AddressTypeName |
| Complexion | ComplexionCode | ComplexionName |
| Built | BuiltCode | BuiltName |
| Eye | EyeCode | EyeName |
| Mouth | MouthCode | MouthName |
| Face | FaceCode | FaceName |
| Chin | ChinCode | ChinName |
| Speech | SpeechCode | SpeechName |
| LanguageDialect | LanguageDialectCode | LanguageDialectName |
| Habit | HabitCode | HabitName |
| Moustaches | MoustachesCode | MoustachesName |
| Color | ColorCode | ColorName |
| Beard | BeardCode | BeardName |
| Hair | HairCode | HairName |
| Nose | NoseCode | NoseName |
| ForeHead | ForeHeadCode | ForeHeadName |
| Deformity | DeformityCode | DeformityName |
| BodyPart | BodyPartCode | BodyPartName |
| CrimeMajor | MajorCode | MajorDetail |
| CrimeMinor | MajorCode, MinorCode | MinorDetail |
| CrimeMethod | MajorCode, MethodCode | MethodDetail |
| CrimeMotive | MotiveCode | MotiveDetail |
| CrimeSpecialFeature | SFeatureCode | SFeatureDetail |
| OccurrenceMajor | MajorCode | MajorDetail |
| OccurrenceMinor | MajorCode, MinorCode | MinorDetail |
| PropertyMajor | MajorCode | MajorDetail |
| PropertyMinor | MajorCode, MinorCode | MinorDetail |
| EntryExit | EntryCode | EntryName |
| Conveyance | ConveyanceCode | ConveyanceName |
| Pahar | PaharCode | PaharDetail |
| StatusCase | StatusCode | StatusName |
| StatusAccused | StatusCode | StatusName |
| CaseNoType | CaseNoTypeCode | CaseNoTypeName |
| SectionDetails | Section_ID | Section_Details |
| State | State_Code | State_Name |
| District | State_Code, District_Code | District_Name |
| PS | State_Code, District_Code, PS_Code | PS_Name |
| Rank | Rank_Code | Rank_Name |
| Posting | PostingCode | PostingName |
| BCCategory | BCCategoryCode | BCCategoryName |
| BCStatus | BCStatusCode | BCStatusName |
| CriminalType | CriminalTypeCode | CriminalTypeName |

Only use master tables that are within the supported database scope. Excluded tables and their reference data must not be queried.

## 6. Column Data Types

The SQL Server schema is the authoritative source for column data types.

The AI agents must:

1. Retrieve the actual SQL type from the schema catalog.
2. Respect numeric, date, text, and bit/boolean types when constructing SQL.
3. Avoid converting a column to another type without a reason.
4. Use the correct date and numeric comparison operators.
5. Never infer a data type from a column name alone.

This document does not replace the SQL schema or DBML catalog.

## 7. Data Availability and NULL Information

The supplied dataset report contains the following metadata:

| Metadata | Meaning |
|---|---|
| TotalRows | Total records reported for the table |
| HasDataCount | Records with a populated value in the column |
| NullCount | Records with NULL in the column |
| NullPercentage | Percentage of records with NULL |
| ExampleValue | Example value from the dataset |
| MasterTable | Related master table or reference information |

Rules:

- NULL is different from zero, an empty string, or a text value such as `NIL`.
- A column with 100% NULL values in the supplied report should not be assumed to always be empty in the live database.
- Dataset statistics are snapshots and may change.
- Do not treat example values as exhaustive lists of valid values.
- Do not interpret a code without checking its reference data.

## 8. Column Naming and Interpretation Rules

1. Use exact column names from the SQL schema.
2. Preserve the original spelling, capitalization, and underscores.
3. Do not correct apparent spelling mistakes in physical column names.
4. Do not assume similarly named columns have the same meaning.
5. Treat columns ending in `Code` or `Codes` as code-related fields, but verify their actual format.
6. Treat audit columns such as `CreatedBy`, `CDateTime`, `UpdatedBy`, and `UDateTime` as record-management metadata unless the question explicitly concerns them.
7. Do not expose sensitive identity, financial, or contact information unless it is necessary for the user's request and permitted by the application's access controls.

## 9. Excluded Tables

The complete excluded-table list is maintained in `02-entities.md`.

The AI agents must not use excluded tables or their columns when retrieving schema context or generating SQL.

This includes excluded AFIS tables, log tables, and the other explicitly listed excluded tables.

## 10. Instructions for AI Agents

When using this dictionary:

1. Identify the relevant entity and table.
2. Retrieve the exact column names from the schema catalog.
3. Check the primary key before constructing joins.
4. Use master mappings when descriptive values are needed.
5. Check composite keys and multi-value columns.
6. Use dataset availability information carefully.
7. Never invent columns, data types, or descriptions.
8. If a required column is not documented, request schema discovery.
9. Never use excluded tables.
10. Treat the SQL schema as authoritative when documentation conflicts with it.

## 11. Source and Accuracy Notes

| Source | Responsibility |
|---|---|
| SQL Server schema / SQL schema file | Actual tables, columns, SQL data types, primary keys |
| Dataset details Excel | Row counts, populated counts, NULL counts, example values, master mappings |
| `01-overview.md` | Overall database purpose and scope |
| `02-entities.md` | Supported entities and excluded tables |
| `03-relationships.md` | Table relationships and join conditions |
| `04-business-rules.md` | Business interpretation and query rules |

**Document:** 05 — Database Data Dictionary  
**Database:** `DB_ICDS_CrimeKundli`  
**Status:** Initial data dictionary. Exact column metadata should be loaded from the authoritative schema catalog.
