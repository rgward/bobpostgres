set phase configuration
try {
    source [file join [file dirname [info script]] hammerdb-common.tcl]
    configure tpcc pg_driver timed
    configure tpcc pg_rampup $env(TPCC_RAMPUP_MINUTES)
    configure tpcc pg_duration $env(TPCC_DURATION_MINUTES)
    foreach key {pg_vacuum pg_partition pg_timeprofile pg_connect_pool pg_dritasnap} {
        configure tpcc $key false
    }
    configure tpcc pg_allwarehouse true
    configure tpcc pg_num_vu 1

    set phase script-generation
    loadscript
    if {![info exists _ED(package)] || [string length $_ED(package)] == 0} {
        error "Timed driver script was not generated"
    }
    puts "Benchmark configuration: timed PostgreSQL TPC-C, $env(TPCC_COUNT_WARE) warehouses, $env(TPCC_BENCHMARK_VUS) workload users plus monitor, $env(TPCC_RAMPUP_MINUTES)+$env(TPCC_DURATION_MINUTES) minutes, TLS required."
    puts "Vacuum, partition, time profiling, connection pooling, and DRITA snapshots are disabled."
    vuset logtotemp 1
    vuset vu $env(TPCC_BENCHMARK_VUS)
    set phase virtual-user-creation
    vucreate
    if {![info exists vustatus] || [dict size $vustatus] != [expr {$env(TPCC_BENCHMARK_VUS) + 1}]} {
        error "Expected $env(TPCC_BENCHMARK_VUS) workload users plus one monitor"
    }

    set phase timed-run
    puts "HAMMERDB_TIMED_RUN_START utc=[clock format [clock seconds] -gmt 1 -format %Y-%m-%dT%H:%M:%SZ]"
    flush stdout
    set runJob [vurun]
    # No time limit: wait for HammerDB to report every virtual user complete.
    while {![vucomplete]} {
        after 1000 {set ::benchmark_tick 1}
        vwait ::benchmark_tick
        unset ::benchmark_tick
    }
    set phase worker-verification
    verify_workers [expr {$env(TPCC_BENCHMARK_VUS) + 1}]
    vudestroy
    puts $runJob
    puts "TPCC_BENCHMARK_WORKERS_SUCCEEDED"
    exit 0
} on error {message options} {
    puts stderr "TPC-C benchmark failed during $phase. Inspect protected HammerDB logs; no retry or data reset was attempted."
    exit 1
}
