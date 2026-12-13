#
# Check that the StorageMonitor plugin is loaded and running, and that the
# CSE reports the free storage in its status.
#
# Requires the CSE's management endpoint: [http]:enableManagementEndpoint=true
#

#
# The StorageMonitor's background worker is running (if [plugin.StorageMonitor]:interval > 0)
# and the status contains the storage information
#

GET {{scheme}}://{{host}}:{{port}}/__mgmt__/status
Authorization: {{authorization}}

HTTP 200

[Asserts]
jsonpath "$.runtime.workers[?(@.name == 'storageMonitor')]" exists
jsonpath "$.runtime.workers[?(@.name == 'storageMonitor')].type" == "Worker"
jsonpath "$.runtime.storage" isCollection
