if {$hdb_version ne "v6.1.1"} {
    error "Expected HammerDB 6.1.1"
}
foreach key {PGHOST PGHOSTADDR PGPORT PGSSLMODE PGUSER PGPASSWORD TPCC_LOAD_RUN_DIR TPCC_DATABASE TPCC_COUNT_WARE} {
    if {![info exists env($key)] || $env($key) eq ""} {
        error "Missing required environment input"
    }
}
dbset db pg
dbset bm TPC-C
set configName ""
foreach key [dict keys $dbdict] {
    if {[dict get $dbdict $key name] eq $rdbms} {
        set configName config$key
        break
    }
}
if {$configName eq ""} {error "PostgreSQL configuration dictionary unavailable"}
upvar #0 $configName pgconfig
proc configure {section key value} {
    upvar #0 $::configName config
    if {![dict exists $config $section $key]} {
        error "Unsupported HammerDB configuration key"
    }
    diset $section $key $value
    if {[dict get $config $section $key] ne $value} {
        error "HammerDB did not apply the requested setting"
    }
}
configure connection pg_host $env(PGHOST)
configure connection pg_port $env(PGPORT)
configure connection pg_sslmode $env(PGSSLMODE)
configure tpcc pg_superuser $env(PGUSER)
configure tpcc pg_user $env(PGUSER)
configure tpcc pg_defaultdbase postgres
configure tpcc pg_dbase $env(TPCC_DATABASE)
configure tpcc pg_count_ware $env(TPCC_COUNT_WARE)
# Keep passwords only in the in-memory configuration; diset persists and logs its values.
foreach key {pg_superuserpass pg_pass} {
    if {![dict exists $pgconfig tpcc $key]} {error "Password configuration key unavailable"}
    dict set pgconfig tpcc $key $env(PGPASSWORD)
}

proc verify_workers {expected} {
    if {![vucomplete] || ![info exists ::vustatus] || [dict size $::vustatus] != $expected} {
        error "Unexpected virtual-user completion or count"
    }
    dict for {user status} $::vustatus {
        if {$status ne "FINISH SUCCESS"} {error "A virtual user did not succeed"}
    }
}
