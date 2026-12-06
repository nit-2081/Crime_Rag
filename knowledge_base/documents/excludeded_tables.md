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