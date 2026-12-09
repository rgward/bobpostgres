set phase configuration
try {
    source [file join [file dirname [info script]] hammerdb-common.tcl]
    configure tpcc pg_num_vu $env(TPCC_LOAD_VUS)
    vuset logtotemp 1
    puts "Load configuration: PostgreSQL TPC-C, $env(TPCC_DATABASE), $env(TPCC_COUNT_WARE) warehouses, $env(TPCC_LOAD_VUS) loaders, TLS required."
    puts "Other HammerDB 6.1.1 defaults are retained in this isolated runtime; no password dictionary is printed."

    set phase buildschema
    buildschema
    # HammerDB 6.1.1 buildschema blocks; waittocomplete is deprecated.
    set phase worker-verification
    verify_workers [expr {$env(TPCC_LOAD_VUS) + 1}]
    vudestroy
    puts "TPCC_SCHEMA_BUILD_SUCCEEDED"
    exit 0
} on error {message options} {
    # Do not print exception text or Tcl stacks: generated scripts can contain credentials.
    puts stderr "TPC-C load failed during $phase. Inspect protected HammerDB logs; partial data was not deleted."
    exit 1
}
