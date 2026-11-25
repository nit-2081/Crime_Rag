"""One-shot generator that seeds the YAML knowledge files.

Combines the parsed DBML structure with the analyst dataset profile to produce:

* ``metadata.yml`` - descriptions, aliases, coded-value notes and master-table
  links for the core tables (the 15 detail-sheet tables) and the lookup/master
  tables they reference.
* ``business_rules.yml`` - domain rules and terminology.

The generated files are a starting point and are meant to be hand-edited
afterward. Re-running overwrites them, so edits should be made only after the
final seed run (or the generator extended). Run explicitly:

    python -m app.knowledge.seed_knowledge
"""

from __future__ import annotations

from pathlib import Path

import yaml

from app.knowledge.dataset_profile import DatasetProfile, load_dataset_profile
from app.knowledge.dbml_parser import ParsedSchema, parse_dbml_file
from app.knowledge.yaml_loader import DEFAULT_METADATA_PATH, DEFAULT_RULES_PATH

# Descriptions for lookup/master tables, keyed by table name.
LOOKUP_TABLE_DESCRIPTIONS = {
    "AddressType": "Types of address (present, permanent, etc.).",
    "Association": "Types of criminal association.",
    "BCCategory": "Bad Character (BC) categories.",
    "BCStatus": "Bad Character (BC) status values.",
    "Beard": "Beard style descriptors.",
    "BodyPart": "Body parts, used to locate marks (scars, tattoos, moles, "
    "burns, leucoderma).",
    "Built": "Body build descriptors.",
    "CaseNoType": "Types of case number.",
    "Caste": "Caste/tribe master list.",
    "Chin": "Chin shape descriptors.",
    "Color": "Colour values (used for hair/beard/moustache colour).",
    "Complexion": "Skin complexion descriptors.",
    "Conveyance": "Conveyance/vehicle types used in crimes.",
    "CrimeMajor": "Major crime categories.",
    "CrimeMethod": "Crime methods, keyed by major + method code.",
    "CrimeMinor": "Minor crime categories, keyed by major + minor code.",
    "CrimeMotive": "Crime motive categories.",
    "CrimeSpecialFeature": "Special features of a crime.",
    "CriminalType": "Classification of criminal.",
    "Deformity": "Physical deformity descriptors.",
    "District": "Districts, keyed by State_Code + District_Code.",
    "Education": "Education levels.",
    "EntryExit": "Methods of entry/exit at a crime scene.",
    "Eye": "Eye descriptors.",
    "Face": "Face shape descriptors.",
    "ForeHead": "Forehead descriptors.",
    "Gender": "Gender values.",
    "Habit": "Habit descriptors.",
    "Hair": "Hair descriptors.",
    "LanguageDialect": "Languages and dialects.",
    "MaritalStatus": "Marital status values.",
    "Moustaches": "Moustache style descriptors.",
    "Mouth": "Mouth descriptors.",
    "Nationality": "Nationalities/countries.",
    "Nose": "Nose descriptors.",
    "Occupation": "Occupations.",
    "OccurrenceMajor": "Major occurrence/offence categories.",
    "OccurrenceMinor": "Minor occurrence/offence categories, keyed by major + "
    "minor code.",
    "PS": "Police stations, keyed by State_Code + District_Code + PS_Code.",
    "Pahar": "Part-of-day (pahar) time segments.",
    "Posting": "Officer posting types.",
    "PropertyMajor": "Major property categories.",
    "PropertyMinor": "Minor property categories, keyed by major + minor code.",
    "Rank": "Police ranks.",
    "Relation": "Relationship types (father, brother, friend, etc.).",
    "Religion": "Religions.",
    "SectionDetails": "Legal act sections.",
    "Speech": "Speech characteristic descriptors.",
    "State": "States/union territories.",
    "StatusAccused": "Status values for an accused in a case.",
    "StatusCase": "Status values for a case.",
    "Teeth": "Teeth descriptors.",
    "Utterance": "Characteristic utterances/phrases.",
}


# Human-readable descriptions for the 15 core tables.
CORE_TABLE_DESCRIPTIONS = {
    "tblCADB_Personal": "Core person record for a criminal/accused individual. "
    "One row per person, keyed by PID. Holds identity, parentage, nationality, "
    "religion, caste, education, occupation, and present/permanent/dossier "
    "address details.",
    "tblCADB_Associate": "Known criminal associates of a person. Multiple rows "
    "per person (PID + SNo).",
    "tblCADB_CloseRelative": "Close relatives of a person. Multiple rows per "
    "person (PID + SNo).",
    "tblCADB_CriminalHistory": "Interrogation and criminal history records for a "
    "person, including interrogating officer details.",
    "tblCADB_DossierRecordStatus": "Completion status flags for the sections of "
    "a person's dossier (personal, physical, etc.).",
    "tblCADB_Family": "Family members of a person. Multiple rows per person "
    "(PID + SNo).",
    "tblCADB_Friend": "Known friends of a person. Multiple rows per person "
    "(PID + SNo).",
    "tblCADB_ModusOperandi": "Modus operandi profile for a person: crime "
    "major/minor/method/motive/special-feature codes, property, conveyance, "
    "utterance and behavioural traits.",
    "tblCADB_PCI": "Prior Crime Information - prior cases/FIRs linked to a "
    "person, including FIR jurisdiction, occurrence codes and case/accused "
    "status.",
    "tblCADB_PCI_ActSection": "Acts and legal sections associated with a prior "
    "crime (PCI) record.",
    "tblCADB_PCI_MajorMinorHead": "Crime major/minor/method heads associated "
    "with a prior crime (PCI) record.",
    "tblCADB_Physical": "Physical description of a person: gender, complexion, "
    "build, facial features, hair, marks (scars, tattoos, moles) and languages "
    "spoken.",
    "tblCADB_PreventiveAction": "Preventive actions taken against a person.",
    "tblCADB_StolenPropertyReceiver": "Receivers of stolen property linked to a "
    "person.",
    "tblCADB_Surities": "Sureties/guarantors associated with a person.",
}

# Column descriptions for core tables, grouped by the column name.
# "Audit" columns repeat across tables and are described once via COMMON_COLUMNS.
COMMON_COLUMN_DESCRIPTIONS = {
    "PID": "Person identifier. Foreign key to tblCADB_Personal.PID; identifies "
    "the person this record belongs to.",
    "SNo": "Serial number within the person. Together with PID it forms the "
    "composite primary key for this one-to-many child table.",
    "FullName": "Full name as recorded.",
    "Parentage": "Parent/guardian name (typically father's name).",
    "Address": "Free-text address as recorded.",
    "MobileNo": "Mobile phone number. Very sparsely populated.",
    "IMEINo": "Mobile device IMEI number. Almost always empty.",
    "ContactDetails": "Additional contact detail. Almost always empty.",
    "Aadhar": "Aadhaar national ID number. Sparsely populated.",
    "VoterID": "Voter ID number. Sparsely populated.",
    "DrivingLicence": "Driving licence number. Sparsely populated.",
    "Passport": "Passport number. Sparsely populated.",
    "InsurencePolicy": "Insurance policy number. Sparsely populated.",
    "PAN": "PAN (tax) number. Sparsely populated.",
    "OtherIDProof": "Any other ID proof. Almost always empty.",
    "BankName": "Bank name. Almost always empty.",
    "BankAccount": "Bank account number. Sparsely populated.",
    "EMail": "Email address. Sparsely populated.",
    "Facebook": "Facebook handle/profile. Sparsely populated.",
    "SocialMediaID": "Other social media identifier. Almost always empty.",
    "Remark": "Free-text remark/notes.",
    "CreatedBy": "User ID (tblUserDetails) of the officer who created the row. "
    "Audit field.",
    "CDateTime": "Timestamp when the row was created. Audit field.",
    "CreateIP": "IP address from which the row was created. Audit field.",
    "UpdateRemark": "Remark recorded on the last update. Audit field.",
    "UpdatedBy": "User ID of the officer who last updated the row. Audit field.",
    "UDateTime": "Timestamp of the last update. Audit field.",
    "UpdateIP": "IP address from which the row was last updated. Audit field.",
    "UpdatedColumns": "Internal binary change-tracking blob. Not meaningful for "
    "queries.",
}

COLUMN_DESCRIPTIONS = {
    "tblCADB_Personal": {
        "PID": "Person identifier. Primary key of the person record; referenced "
        "as a foreign key by all other tblCADB_* tables.",
        "FirstName": "Person's first name.",
        "MiddleName": "Person's middle name. Often empty.",
        "LastName": "Person's last/surname. Often empty.",
        "FullName": "Person's complete name.",
        "Alias1": "First known alias / nickname.",
        "Alias2": "Second known alias / nickname.",
        "ParentageTypeCode": "Relationship of the parentage name to the person "
        "(e.g. father). Joins to Relation.RelationCode.",
        "Parentage": "Parent/guardian name (usually father's name).",
        "ParentageAlias1": "First alias of the parentage.",
        "ParentageAlias2": "Second alias of the parentage.",
        "BirthDate": "Date of birth. Mostly empty; Age/BirthYear are more "
        "reliable.",
        "Age": "Age of the person in years.",
        "BirthYear": "Year of birth as text.",
        "NationalityCode": "Nationality. Joins to Nationality.Nation_ID.",
        "ReligionCode": "Religion. Joins to Religion.ReligionCode.",
        "CasteCode": "Caste/tribe. Joins to CasteTribe.CasteCode.",
        "EducationCode": "Education level. Joins to Education.EducationCode.",
        "OccupationCode": "Occupation. Joins to Occupation.OccupationCode.",
        "MaritalStatusCode": "Marital status. Joins to "
        "MaritalStatus.MaritalCode.",
        "PrisonerNo": "Prisoner number, if incarcerated.",
        "PresentAddressType": "Type of present address. Joins to "
        "AddressType.AddressTypeCode.",
        "PresentAddress": "Current residential address.",
        "PresentVillage": "Present village/locality.",
        "PresentCountryCode": "Present country. Joins to Nationality.Nation_ID.",
        "PresentStateCode": "Present state. Joins to State.State_Code.",
        "PresentDistrictCode": "Present district. Joins to District "
        "(State_Code + District_Code).",
        "PresentPSCode": "Present police station. Joins to PS "
        "(State_Code + District_Code + PS_Code).",
        "PresentPINcode": "Present address PIN code.",
        "Same_PresentPermanent": "'Y' if the permanent address is the same as "
        "the present address.",
        "PermanentAddressType": "Type of permanent address. Joins to "
        "AddressType.AddressTypeCode.",
        "PermanentAddress": "Permanent residential address.",
        "PermanentVillage": "Permanent village/locality.",
        "PermanentCountryCode": "Permanent country. Joins to "
        "Nationality.Nation_ID.",
        "PermanentStateCode": "Permanent state. Joins to State.State_Code.",
        "PermanentDistrictCode": "Permanent district. Joins to District.",
        "PermanentPSCode": "Permanent police station. Joins to PS.",
        "PermanentPINCode": "Permanent address PIN code.",
        "IsBC": "'Y' if the person is a declared Bad Character (BC).",
        "BC_StateCode": "State where declared a Bad Character. Joins to State.",
        "BC_DistrictCode": "District of BC declaration. Joins to District.",
        "BC_PSCode": "Police station of BC declaration. Joins to PS.",
        "BC_DeclaredDate": "Date declared a Bad Character.",
        "BC_CategoryCode": "Bad Character category. Joins to "
        "BCCategory.BCCategoryCode.",
        "HistorySheetNo": "History sheet number for the bad character.",
        "BC_StatusCode": "Bad Character status. Joins to BCStatus.BCStatusCode.",
        "OtherPIN": "Other personal identification number.",
        "CriminalTypeCode": "Type/classification of criminal. Joins to "
        "CriminalType.CriminalTypeCode.",
        "IsIdentified": "'Y' if the person has been identified.",
        "DossierDate": "Date the dossier was opened.",
        "DossierNo": "Dossier number.",
        "DossierStateCode": "State owning the dossier. Joins to State.",
        "DossierDistrictCode": "District owning the dossier. Joins to District.",
        "DossierPSCode": "Police station owning the dossier. Joins to PS.",
        "TakenName": "Name of the officer who took/compiled the dossier.",
        "TakenRankCode": "Rank of that officer. Joins to Rank.Rank_Code.",
        "TakenPIS": "PIS (service) number of that officer.",
        "TakenStateCode": "State of that officer. Joins to State.",
        "TakenDistrictCode": "District of that officer. Joins to District.",
        "TakenPSCode": "Police station of that officer. Joins to PS.",
        "TakenPostingCode": "Posting type of the officer who took the dossier. "
        "Joins to Posting.PostingCode.",
        "BC_Comment": "Free-text comment about the Bad Character declaration.",
        "HenryCode": "Henry fingerprint classification code.",
        "Barcode": "Record barcode. Almost always empty.",
        "PersonalFileNo": "Personal file number.",
        "Code_FullName": "Phonetic/Soundex code(s) for the full name, used for "
        "fuzzy name search.",
        "Code_Alias": "Phonetic code(s) for the aliases.",
        "Code_Parentage": "Phonetic code(s) for the parentage name.",
        "Code_ParentageAlias": "Phonetic code(s) for the parentage aliases.",
    },
    "tblCADB_Physical": {
        "GenderCode": "Gender. Joins to Gender.GenderCode.",
        "HeightInCM": "Height in centimetres.",
        "ComplexionCode": "Skin complexion. Joins to "
        "Complexion.ComplexionCode.",
        "BuiltCode": "Body build. Joins to Built.BuiltCode.",
        "EyeTypeCodes": "Eye description code(s). Joins to Eye.EyeCode.",
        "MouthTypeCodes": "Mouth description code(s). Joins to Mouth.MouthCode.",
        "FaceTypeCodes": "Face shape code(s). Joins to Face.FaceCode.",
        "ChinTypeCodes": "Chin description code(s). Joins to Chin.ChinCode.",
        "SpeechCodes": "Speech characteristic code(s). Joins to "
        "Speech.SpeechCode.",
        "LangSpokenCodes": "Languages/dialects spoken. Joins to "
        "LanguageDialect.LanguageDialectCode.",
        "HabitTypeCodes": "Habit code(s). Joins to Habit.HabitCode.",
        "MushStyleCodes": "Moustache style code(s). Joins to "
        "Moustaches.MoustachesCode.",
        "MushColorCodes": "Moustache colour code(s). Joins to Color.ColorCode.",
        "BearedStyleCodes": "Beard style code(s). Joins to Beard.BeardCode.",
        "BearedColorCodes": "Beard colour code(s). Joins to Color.ColorCode.",
        "HairTypeCodes": "Hair type code(s). Joins to Hair.HairCode.",
        "NoseTypeCodes": "Nose shape code(s). Joins to Nose.NoseCode.",
        "TeethTypeCodes": "Teeth description code(s). Joins to Teeth.TeethCode.",
        "ForeHeadTypeCodes": "Forehead shape code(s). Joins to "
        "ForeHead.ForeHeadCode.",
        "DeformityCodes": "Physical deformity code(s). Joins to "
        "Deformity.DeformityCode.",
        "BurnMarksCodes": "Body part(s) with burn marks. Joins to "
        "BodyPart.BodyPartCode.",
        "LeucodermaCodes": "Body part(s) with leucoderma. Joins to "
        "BodyPart.BodyPartCode.",
        "MoleCodes": "Body part(s) with moles. Joins to BodyPart.BodyPartCode.",
        "ScarCodes": "Body part(s) with scars. Joins to BodyPart.BodyPartCode.",
        "TattooCodes": "Body part(s) with tattoos. Joins to "
        "BodyPart.BodyPartCode.",
    },
    "tblCADB_ModusOperandi": {
        "CrimeMajorCodes": "Major crime category code(s). Multi-valued, "
        "'$'-separated. Joins to CrimeMajor.MajorCode.",
        "CrimeMinorCodes": "Minor crime category code(s). Multi-valued, "
        "'$'-separated. Joins to CrimeMinor.MinorCode.",
        "CrimeMethodCodes": "Crime method code(s). Multi-valued, '$'-separated. "
        "Joins to CrimeMethod.MethodCode.",
        "CrimeSpecialFeatureCodes": "Special-feature code(s) of the crime. "
        "Joins to CrimeSpecialFeature.SFeatureCode.",
        "CrimeMotiveCodes": "Motive code(s). Joins to CrimeMotive.MotiveCode.",
        "ActualEntryCode": "Method of entry to the crime scene. Joins to "
        "EntryExit.EntryCode.",
        "ActualRetreatCode": "Method of retreat from the crime scene.",
        "TimeOfCrimeCode": "Coded time-of-crime indicator.",
        "TypeOfImplement": "Implements/weapons used (free text).",
        "PropertyMajorCode": "Major category of targeted property. Joins to "
        "PropertyMajor.MajorCode.",
        "PropertyMinorCode": "Minor category of targeted property. Joins to "
        "PropertyMinor.MinorCode.",
        "PlaceMajorCode": "Major category of the place of crime.",
        "PlaceMinorCode": "Minor category of the place of crime.",
        "UtteranceCode": "Characteristic utterance/phrase used. Joins to "
        "Utterance.UtteranceCode.",
        "MOSkillsCode": "Special skill associated with the modus operandi.",
        "TaleMarks": "Telltale marks/signatures left at scenes (free text).",
        "Weakness": "Known weakness of the criminal (free text).",
        "DialectUsedCodes": "Dialect(s) used during the crime.",
        "ConveyanceCodes": "Conveyance/vehicle used. Joins to "
        "Conveyance.ConveyanceCode.",
        "SmokingInfo": "Smoking-related habit info (free text).",
        "AdvocateInfo": "Associated advocate info (free text).",
        "WeakPoint": "Weak point of the criminal (free text).",
        "OverInterogation": "Behaviour observed during interrogation.",
        "VisitedAddress": "Addresses the criminal is known to visit.",
        "Habit": "General habits (free text).",
        "AreaOfOperation": "Geographic area the criminal operates in.",
    },
    "tblCADB_PCI": {
        "SNo": "Serial number of the prior case within the person (part of the "
        "composite key with PID).",
        "CaseNoType": "Type of case number. Joins to CaseNoType.CaseNoTypeCode.",
        "FIR_No": "FIR (First Information Report) number of the prior case.",
        "FIR_Date": "Date the FIR was registered.",
        "FIR_Year": "Year of the FIR.",
        "FIR_State": "State where the FIR was registered. Joins to State.",
        "FIR_District": "District of the FIR. Joins to District.",
        "FIR_PS": "Police station of the FIR. Joins to PS.",
        "PCN": "Prior case / crime number.",
        "CrimeFromTime": "Start time of the crime.",
        "CrimeToTime": "End time of the crime.",
        "TimeOfCrimeCode_Pahar": "Coded part-of-day (pahar) of the crime. Joins "
        "to Pahar.PaharCode.",
        "ArrestDate": "Date of arrest for this case.",
        "ArrestTime": "Time of arrest.",
        "OccurrenceMajorCode": "Major occurrence/offence category. Joins to "
        "OccurrenceMajor.MajorCode.",
        "OccurrenceMinorCode": "Minor occurrence/offence category. Joins to "
        "OccurrenceMinor.MinorCode.",
        "StatusCaseCode": "Status of the case. Joins to StatusCase.StatusCode.",
        "StatusAccusedCode": "Status of the accused in the case. Joins to "
        "StatusAccused.StatusCode.",
        "StatusDate": "Date the status was recorded.",
        "CrimeSpecialFeatureCodes": "Special-feature code(s) of the crime. Joins "
        "to CrimeSpecialFeature.SFeatureCode.",
        "CrimeMotiveCodes": "Motive code(s) of the crime. Joins to "
        "CrimeMotive.MotiveCode.",
        "Other_PS": "Other police station involved (free text).",
    },
    "tblCADB_PCI_ActSection": {
        "PCI_SNo": "Serial number of the related PCI (prior case) record.",
        "SNo": "Serial number of this act/section row within the PCI record.",
        "SectionID": "Legal section. Joins to SectionDetails.Section_ID.",
        "ActName": "Name of the act (e.g. Bhartiya Nyaya Sanhita).",
        "UnderSection": "Section number applied under the act.",
    },
    "tblCADB_PCI_MajorMinorHead": {
        "PCI_SNo": "Serial number of the related PCI (prior case) record.",
        "SNo": "Serial number of this head row within the PCI record.",
        "MajorCode": "Crime major head code for the prior case. Joins to "
        "CrimeMajor.MajorCode.",
        "MinorCode": "Crime minor head code. Joins to CrimeMinor.MinorCode.",
        "MethodCode": "Crime method head code. Joins to CrimeMethod.MethodCode.",
    },
    "tblCADB_CriminalHistory": {
        "InterogationDate": "Date of the interrogation.",
        "OfficerName": "Name of the interrogating officer.",
        "OfficerRankCode": "Rank of the officer. Joins to Rank.Rank_Code.",
        "OfficerPISNo": "PIS (service) number of the officer.",
        "OfficerStateCode": "State of the officer. Joins to State.",
        "OfficerDistrictCode": "District of the officer. Joins to District.",
        "OfficerPSCode": "Police station of the officer. Joins to PS.",
        "OfficerPSName": "Police station name (free text).",
        "Document": "Interrogation report / case document text.",
        "DocumentFile": "Binary document attachment. Almost always empty.",
        "GangName": "Name of the gang, if any.",
        "GangDetails": "Details about the gang.",
    },
    "tblCADB_Associate": {
        "PrisonID": "Prison ID of the associate, if any.",
        "AssociateCode": "Type of association. Joins to "
        "Association.AssociationCode.",
    },
    "tblCADB_CloseRelative": {
        "RelationCode": "Relationship of the relative to the person. Joins to "
        "Relation.RelationCode.",
    },
    "tblCADB_Family": {
        "RelationCode": "Relationship of the family member to the person. Joins "
        "to Relation.RelationCode.",
    },
    "tblCADB_Friend": {
        "VisitorID": "Jail visitor ID of the friend, if any.",
    },
    "tblCADB_StolenPropertyReceiver": {
        "RelationCode": "Relationship of the receiver to the person. Joins to "
        "Relation.RelationCode.",
    },
    "tblCADB_Surities": {
        "RelationCode": "Relationship of the surety to the person. Joins to "
        "Relation.RelationCode.",
    },
    "tblCADB_PreventiveAction": {
        "ActionDate": "Date the preventive action was taken.",
        "ActionTaken": "Description of the preventive action taken.",
    },
    "tblCADB_DossierRecordStatus": {
        "Personal": "Completion flag for the Personal section "
        "(N=not done, P=partial, C=complete).",
        "Physical": "Completion flag for the Physical section.",
        "PriviousCaseInvolvement": "Completion flag for the Prior Case section.",
        "ModusOperandi": "Completion flag for the Modus Operandi section.",
        "CriminalHistory": "Completion flag for the Criminal History section.",
        "Family": "Completion flag for the Family section.",
        "CloseRelative": "Completion flag for the Close Relative section.",
        "Friend": "Completion flag for the Friend section.",
        "Associate": "Completion flag for the Associate section.",
        "LawyerDetails": "Completion flag for the Lawyer Details section.",
        "TracingAccused": "Completion flag for the Tracing Accused section.",
        "StolenProperty": "Completion flag for the Stolen Property section.",
        "Sureties": "Completion flag for the Sureties section.",
        "ExternmentDetail": "Completion flag for the Externment section.",
        "WrittenOral": "Completion flag for the Written/Oral section.",
        "Surveillance": "Completion flag for the Surveillance section.",
        "PreventiveAction": "Completion flag for the Preventive Action section.",
        "PresentLivelihood": "Completion flag for the Present Livelihood "
        "section.",
        "Document": "Completion flag for the Document section.",
        "CourtDisposal": "Completion flag for the Court Disposal section.",
        "AccussedDisposal": "Completion flag for the Accused Disposal section.",
        "Mugshot": "Availability flag for the mugshot/photo.",
    },
}


def _describe_column(table_name: str, column_name: str) -> str:
    table_map = COLUMN_DESCRIPTIONS.get(table_name, {})
    if column_name in table_map:
        return table_map[column_name]
    return COMMON_COLUMN_DESCRIPTIONS.get(column_name, "")


CORE_TABLE_ALIASES = {
    "tblCADB_Personal": ["person", "criminal", "accused", "individual"],
    "tblCADB_ModusOperandi": ["modus operandi", "mo", "method of operation"],
    "tblCADB_Physical": ["physical description", "appearance", "features"],
    "tblCADB_PCI": ["prior crime", "prior case", "previous case", "fir history"],
    "tblCADB_CriminalHistory": ["criminal history", "interrogation"],
    "tblCADB_Family": ["family", "family members"],
    "tblCADB_Associate": ["associate", "associates", "gang"],
    "tblCADB_Friend": ["friend", "friends"],
}

BUSINESS_RULES = [
    "PID is the central person identifier. tblCADB_Personal has one row per "
    "person (PID is the primary key). All other tblCADB_* tables relate back to "
    "a person through PID.",
    "The relationship from tblCADB_Personal to the other tblCADB_* tables is "
    "one-to-many: a person may have many associates, relatives, family members, "
    "friends, prior crimes, preventive actions and sureties.",
    "When counting people, count distinct PID values; do not count rows in "
    "one-to-many child tables, which would overcount.",
    "The database declares no foreign keys. Join relationships are maintained in "
    "the knowledge layer: analyst-declared (from the dataset profile) are high "
    "confidence; name-inferred relationships are lower confidence.",
    "Most coded columns store a numeric or short code that must be joined to its "
    "master/lookup table to obtain a human-readable name (for example "
    "GenderCode -> Gender.GenderCode -> gender name).",
    "Some modus-operandi and physical columns store multiple codes in a single "
    "field separated by '$' (for example CrimeMajorCodes = '30$54'). These are "
    "multi-valued and may need splitting before joining to a master table.",
    "District is identified by State_Code + District_Code together, and PS "
    "(police station) by State_Code + District_Code + PS_Code. Joins to District "
    "and PS are composite.",
    "Do not carry a filter from a previous question into a new one unless the "
    "user restates it.",
]

DOMAIN_TERMS = {
    "PCI": "Prior Crime Information - a prior case or FIR linked to a person.",
    "PID": "Person identifier - the primary key of tblCADB_Personal.",
    "MO": "Modus operandi - a person's characteristic method of committing "
    "crime.",
    "FIR": "First Information Report - the initial recorded report of an "
    "offence.",
    "PS": "Police Station.",
    "dossier": "A compiled record of a known criminal.",
    "surety": "A person who guarantees an accused's appearance (bail).",
}


def _collect_core_and_lookup(
    profile: DatasetProfile, schema: ParsedSchema
) -> tuple[list[str], list[str]]:
    core = list(profile.tables.keys())
    lookups: set[str] = set()
    for table in profile.tables.values():
        for col in table.columns:
            if col.master_table and schema.get_table(col.master_table):
                lookups.add(col.master_table)
    lookups -= set(core)
    return core, sorted(lookups)


def _column_entry(
    profile_col, parsed_type: str | None, description: str = ""
) -> dict:
    entry: dict = {"description": description}
    if parsed_type:
        entry["type"] = parsed_type
    if profile_col is not None:
        if profile_col.example:
            entry["example"] = profile_col.example
        if profile_col.null_pct is not None:
            entry["null_pct"] = profile_col.null_pct
        if profile_col.master_table:
            entry["master_table"] = profile_col.master_table
            if profile_col.master_column:
                entry["master_column"] = profile_col.master_column
    return entry


def build_metadata_document(
    profile: DatasetProfile, schema: ParsedSchema
) -> dict:
    core, lookups = _collect_core_and_lookup(profile, schema)
    tables_doc: dict = {}

    # Core tables (rich: descriptions + per-column profile).
    for name in core:
        parsed = schema.get_table(name)
        prof_table = profile.tables.get(name)
        columns_doc: dict = {}
        if parsed:
            for col in parsed.columns:
                prof_col = prof_table.get_column(col.name) if prof_table else None
                columns_doc[col.name] = _column_entry(
                    prof_col,
                    col.data_type,
                    description=_describe_column(name, col.name),
                )
        tables_doc[name] = {
            "description": CORE_TABLE_DESCRIPTIONS.get(name, ""),
            "aliases": CORE_TABLE_ALIASES.get(name, []),
            "is_core": True,
            "is_lookup": False,
            "row_count": profile.row_counts.get(name),
            "columns": columns_doc,
        }

    # Lookup/master tables (lighter: structure + code/name hint).
    for name in lookups:
        parsed = schema.get_table(name)
        columns_doc = {}
        if parsed:
            pk_cols = set(parsed.primary_key_columns)
            for col in parsed.columns:
                desc = ""
                lname = col.name.lower()
                if col.name in pk_cols and (
                    lname.endswith("code") or lname.endswith("_id")
                ):
                    desc = "Primary-key code value joined from core tables."
                elif lname.endswith("name") or lname.endswith("detail"):
                    desc = "Human-readable label for the code."
                columns_doc[col.name] = {"description": desc, "type": col.data_type}
        base_desc = LOOKUP_TABLE_DESCRIPTIONS.get(name, "")
        tables_doc[name] = {
            "description": (
                f"Lookup/master table. {base_desc} Resolves codes used by core "
                "tables to their human-readable names."
            ).strip(),
            "aliases": [],
            "is_core": False,
            "is_lookup": True,
            "row_count": profile.row_counts.get(name),
            "columns": columns_doc,
        }

    return {"tables": tables_doc}


def build_rules_document() -> dict:
    return {
        "business_rules": BUSINESS_RULES,
        "domain_terms": DOMAIN_TERMS,
    }


def write_yaml(document: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            document,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
            width=100,
        ),
        encoding="utf-8",
    )


def seed() -> tuple[int, int, int]:
    schema = parse_dbml_file()
    profile = load_dataset_profile()

    metadata_doc = build_metadata_document(profile, schema)
    rules_doc = build_rules_document()

    write_yaml(metadata_doc, DEFAULT_METADATA_PATH)
    write_yaml(rules_doc, DEFAULT_RULES_PATH)

    core, lookups = _collect_core_and_lookup(profile, schema)
    return len(core), len(lookups), len(rules_doc["business_rules"])


if __name__ == "__main__":
    n_core, n_lookup, n_rules = seed()
    print(f"Seeded metadata.yml: {n_core} core tables, {n_lookup} lookup tables")
    print(f"Seeded business_rules.yml: {n_rules} rules")
