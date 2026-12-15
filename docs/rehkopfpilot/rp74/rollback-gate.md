# RP-74 AGNOS and application rollback gate

The supported route back to RehkopfPilot after an AGNOS 20.8 trial remains unproven. This gate records what the pinned source can establish and what requires a separately approved parked rehearsal. RP-71 map preparation has its own approval and schedule.

## Evidence from the pinned source

| Check | RehkopfPilot `a8522a146` | Stock 1.0 source `8773a6b3f` |
| --- | --- | --- |
| Expected AGNOS in `launch_env.sh` | 19.9 | 20.8, also specified by staging package `4cbaf87aa` |
| Manifest blob at `openpilot/common/hardware/comma/agnos.json` | `96803bdb859c53b6ef3130c683f7730164c7daff` | `e06939c88e3318bbd76cb52af28b70bbe92a8535` |
| Partition comparison | Seven A/B entries | Same partition names. Raw image hashes differ for `xbl`, `abl`, `boot`, and `system`; the system image field drops from 4,718,592,000 to 2,147,483,648 bytes. |

The launcher checks the running AGNOS version and uses the manifest when the expected version differs. The updater verifies the other boot slot before selecting it. On the fork, `openpilot/system/ui/restore_previous.py` can swap in a complete staged application backup. Its tests exercise filesystem restoration, while rebooting starts a separate AGNOS check. That backup can disappear after the new installation runs. Firmware is separate too. The fork's panda service compares a device signature to its expected image and can flash on a mismatch.

Comma documents USB flashing as a recovery path to a clean factory state and says it erases device data. The published procedure installs the current official release during setup. Availability of a supported USB recovery path to the exact RehkopfPilot application and AGNOS 19.9 still needs confirmation. [Official comma flashing instructions](https://comma.ai/support/flash-your-comma)

## Evidence required before releasing a platform candidate

| Stage | Evidence to record |
| --- | --- |
| Authorize and prepare | Patrick names the parked rehearsal device and approves the exact candidate and recovery method. Record the current application revision, AGNOS version and boot slot, panda firmware identity, verified backup inventory, and the documented recovery path. A separate named approval covers any procedure that will erase data. |
| Confirm backups | Preserve the install identity, supported settings backup, map archive checksum, and any trip recordings Patrick wants retained. Verify recoverability and record only backup locations, counts, and checksums that are safe to share. Keep secret values and private footage out of the report. |
| Verify the candidate | Confirm the intended application, supported AGNOS version, healthy processes and matching panda firmware while parked. Record timing, startup errors and whether the app backup is still available. |
| Verify return to the fork | Confirm the exact baseline application commit boots on expected AGNOS 19.9 with the correct panda image, expected settings, intact data, and working parked navigation. Record the actual boot-slot and firmware observations after a further clean boot. |
| Confirm fallback readiness | Establish the documented recovery path, cable, access, backup recovery and known target image before treating it as a fallback. Record the results separately if Patrick approves an erasing rehearsal. |

Any failed boot, missing backup, unverified firmware or unsupported recovery path keeps the platform candidate off the van. A passing parked rehearsal supplies rollback evidence. Road acceptance follows its own project gates.

## Reproduce the source check

Use the pinned Git refs to inspect `launch_env.sh`, `launch_chffrplus.sh`, and `openpilot/common/hardware/comma/{agnos.py,agnos.json}`. Compare manifest entries by partition name, then compare their `hash_raw`, `size`, and `has_ab` fields. The source check above did not contact a device or download firmware images.
