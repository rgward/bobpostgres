try {
    package require Pgtcl
    if {[info commands pg_connect] eq ""} {
        error "Pgtcl did not expose pg_connect"
    }
    if {[info exists env(PGHOST)] && $env(PGHOST) ne ""} {
        set connection [pg_connect -conninfo {connect_timeout=15 application_name=horizondb-centralus-preflight options='-c default_transaction_read_only=on -c statement_timeout=15000'}]
        set result [pg_exec $connection "SELECT current_user, current_setting('server_version_num')::integer, current_setting('ssl')"]
        if {[pg_result $result -status] ne "PGRES_TUPLES_OK" ||
            [pg_result $result -numTuples] != 1} {
            error "Pgtcl authenticated query failed"
        }
        lassign [pg_result $result -getTuple 0] username version ssl
        pg_result $result -clear
        pg_disconnect $connection
        if {$username ne $env(PGUSER) || $version < 170000 || $version >= 180000 || $ssl ne "on"} {
            error "Pgtcl identity, PostgreSQL version, or TLS check failed"
        }
        puts "PGTCL_TLS_PREFLIGHT_SUCCEEDED"
    } else {
        puts "PGTCL_PACKAGE_READY version=[package require Pgtcl]"
    }
    exit 0
} on error {message} {
    puts stderr "PGTCL_PREFLIGHT_FAILED: $message"
    exit 1
}
