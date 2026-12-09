set phase configuration
try {
    source [file join [file dirname [info script]] hammerdb-common.tcl]
    if {$env(PGSSLMODE) ne "verify-full" || ![file isfile $env(PGSSLROOTCERT)]} {
        error "Certificate-verified TLS is required"
    }
    package require Pgtcl
    set phase native-driver-connect
    set connection [pg_connect -conninfo {dbname=postgres connect_timeout=15 application_name=hammerdb-centralus-windows options='-c default_transaction_read_only=on -c statement_timeout=15000'}]
    set phase native-driver-query
    set result [pg_exec $connection "
        SELECT current_user, current_setting('server_version_num')::integer,
               EXISTS(SELECT 1 FROM pg_database WHERE datname='$env(TPCC_DATABASE)')
    "]
    if {[pg_result $result -status] ne "PGRES_TUPLES_OK" ||
        [pg_result $result -numTuples] != 1} {
        error "Native Pgtcl query failed"
    }
    lassign [pg_result $result -getTuple 0] username version exists
    pg_result $result -clear
    pg_disconnect $connection
    if {$username ne $env(PGUSER)} { error "Native Pgtcl user differs from plan" }
    if {$version < 170000 || $version >= 180000} { error "Native Pgtcl requires PostgreSQL 17" }
    if {[info exists env(TPCC_BENCHMARK_PREFLIGHT)] &&
        $env(TPCC_BENCHMARK_PREFLIGHT) eq "1" && $exists ne "t"} {
        error "Benchmark target database is missing"
    }
    puts "HAMMERDB_TLS_PREFLIGHT_SUCCEEDED"
    exit 0
} on error {message options} {
    puts stderr "HAMMERDB_PREFLIGHT_FAILED phase=$phase; no schema build started."
    exit 1
}
