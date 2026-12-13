#
# Check that the AdmissionControl plugin refuses CREATE requests while the storage
# level is critical, and that exempt originators, RETRIEVE and DELETE requests are
# still allowed.
#
# This test needs the StorageMonitor plugin, and the following settings, so that the
# storage level is critical as soon as the CSE starts:
#
#	[plugin.StorageMonitor]
#	warningPercent=99
#	criticalPercent=98
#
#	[plugin.AdmissionControl]
#	exemptOriginators=CAdmin
#
# The settings in [plugin.AdmissionControl.storage] must have their default values.
#

#
# Registering an AE (a CREATE request) is refused
#

POST {{scheme}}://{{host}}:{{port}}/-
Authorization: {{authorization}}
X-M2M-ORIGIN: CadmissionControlTest
X-M2M-RI: {{newUuid}}
X-M2M-RVI: {{release-version}}
Content-Type: application/json;ty=2
{
  "m2m:ae": {
    "rn": "admissionControlTest",
    "api": "Nadmission-control.example.com",
    "rr": false,
    "srv": ["{{release-version}}"]
  }
}

HTTP 500

[Asserts]
header "X-M2M-RSC" == "5000"
jsonpath "$['m2m:dbg']" contains "storage: critical"


#
# A CREATE request from an exempt originator is accepted
#

POST {{scheme}}://{{host}}:{{port}}/-
Authorization: {{authorization}}
X-M2M-ORIGIN: {{exempt-originator}}
X-M2M-RI: {{newUuid}}
X-M2M-RVI: {{release-version}}
Content-Type: application/json;ty=3
{
  "m2m:cnt": {
    "rn": "admissionControlTest"
  }
}

HTTP 201

[Asserts]
header "X-M2M-RSC" == "2001"


#
# RETRIEVE requests are never refused
#

GET {{scheme}}://{{host}}:{{port}}/-/admissionControlTest
Authorization: {{authorization}}
X-M2M-ORIGIN: {{exempt-originator}}
X-M2M-RI: {{newUuid}}
X-M2M-RVI: {{release-version}}

HTTP 200

[Asserts]
header "X-M2M-RSC" == "2000"


#
# UPDATE requests are not refused with the default settings (operations=create)
#

PUT {{scheme}}://{{host}}:{{port}}/-/admissionControlTest
Authorization: {{authorization}}
X-M2M-ORIGIN: {{exempt-originator}}
X-M2M-RI: {{newUuid}}
X-M2M-RVI: {{release-version}}
Content-Type: application/json
{
  "m2m:cnt": {
    "lbl": ["admissionControlTest"]
  }
}

HTTP 200

[Asserts]
header "X-M2M-RSC" == "2004"


#
# DELETE requests are never refused
#

DELETE {{scheme}}://{{host}}:{{port}}/-/admissionControlTest
Authorization: {{authorization}}
X-M2M-ORIGIN: {{exempt-originator}}
X-M2M-RI: {{newUuid}}
X-M2M-RVI: {{release-version}}

HTTP 200

[Asserts]
header "X-M2M-RSC" == "2002"
