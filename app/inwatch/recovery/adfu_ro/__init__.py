"""adfu_ro: read-only ADFU eMMC dump host tool for the DT Ultra 4 Pro (Actions ATS3085S "leopard").

The tool can only:
  * talk to the boot ROM (inquiry, RAM write/read-back of the loader into its fixed RAM window, run),
  * talk to the leopard loader adfus_u.bin (storage init `is` with sub=1, storage read `rs`,
    end of session `af` with sub=1 = watchdog reset),
  * verify a dump file offline.

No code path builds an erase packet. The only storage write is step G6 (canary.py): the bytes just read from the
single allow-listed block constants.G6_TARGET, written back to it unchanged, behind the "g6" guard profile and
--real --i-have-user-approval-for-G6. See README.md.
Default transport is an in-process mock; real USB needs --real plus an explicit approval flag.
"""

__version__ = "0.1.0"
