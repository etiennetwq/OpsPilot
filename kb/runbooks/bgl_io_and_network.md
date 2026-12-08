# Blue Gene/L Application I/O & Interconnect Runbook

## CIOD Daemon & Message Prefix Read Errors
Application failures reporting `ciod: failed to read message prefix` or `socket` errors in the APP subsystem point to broken control-stream communication between compute nodes and I/O nodes. Verify whether parallel Lustre mount errors (`KERNMNTF`) or network timeouts occurred in the same time window.

## Torus / Tree Network & LinkCard Degradation
`LINKCARD`, `torus receiver`, and `tree network` packet or CRC errors indicate physical interconnect instability or failing link cards. Compare affected node coordinates across racks to isolate single-cable issues versus midplane switch failures.
