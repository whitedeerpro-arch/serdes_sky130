drc off
cd /home/host/Desktop/workspace/simple_serdes_fork1/analog/pll/sspd/layout/variants/sspd_5g_pdk
load sspd_5g_pdk
select top cell
drc on
drc style drc(full)
drc check
drc catchup
puts "DRC_TOTAL [drc list count total]"
foreach {why boxes} [drc listall why] { puts "DRC_RULE [llength $boxes] | $why" }
quit -noprompt
