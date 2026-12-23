#!/bin/bash
# Load the Radioberry driver, which also loads the gateware. Run by rb-driver.service as root: load_driver.sh DRIVER_DIR GROUP
set -eu
if [ ! -e /dev/radioberry ]; then
    dtoverlay -d "$1" radioberry
    insmod "$1/radioberry.ko"
    for _ in $(seq 50); do [ -e /dev/radioberry ] && break; sleep 0.1; done
fi
chown "root:$2" /dev/radioberry
chmod 660 /dev/radioberry
