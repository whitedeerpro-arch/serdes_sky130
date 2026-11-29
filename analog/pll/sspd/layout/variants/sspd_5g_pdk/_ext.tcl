drc off
cd /home/host/Desktop/workspace/simple_serdes_fork1/analog/pll/sspd/layout/variants/sspd_5g_pdk
load sspd_5g_pdk
select top cell
extract all
ext2spice lvs
ext2spice -o sspd_5g_pdk_lvs.spice
ext2spice cthresh 0
ext2spice extresist on
ext2spice -o sspd_5g_pdk_pex.spice
quit
