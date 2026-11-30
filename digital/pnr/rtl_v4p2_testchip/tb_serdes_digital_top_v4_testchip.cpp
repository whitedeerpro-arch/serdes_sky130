// Comprehensive Verilator C++ Functional Regression for serdes_digital_top_v4_testchip (v4p2_testchip)
// Covers all 8 mandatory silicon bringup & DFT verification gates!
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>

#include "Vserdes_digital_top_v4_testchip.h"
#include "verilated.h"

namespace {

static uint64_t g_sim_ps = 0;

struct TestHarness {
    Vserdes_digital_top_v4_testchip dut;

    // Clock enables & half-periods (ps) — distinct frequencies to verify clk_obs_out unambiguously!
    bool en_ref = false;   uint64_t hp_ref = 2000;   // 250.0 MHz (4.0 ns)
    bool en_txw = false;   uint64_t hp_txw = 1600;   // 312.5 MHz (3.2 ns)
    bool en_rxw = false;   uint64_t hp_rxw = 1600;   // 312.5 MHz (3.2 ns)
    bool en_fb  = false;   uint64_t hp_fb  = 2500;   // 200.0 MHz (5.0 ns, distinct from ref for obs check!)

    uint64_t next_ref = 2000;
    uint64_t next_txw = 1600;
    uint64_t next_rxw = 1600;
    uint64_t next_fb  = 2500;

    // External analog models
    bool ext_loopback_en = false;
    int  ext_shift       = 0;
    bool ext_corrupt     = false;
    bool ext_cdr_stim    = false;
    bool pll_model_en    = false;
    uint32_t pll_target_code = 18;
    uint64_t chan_sr     = 0;

    // Telemetry observers
    uint64_t ber_err_high_rx_cyc = 0;
    bool     saw_ber_err_pulse   = false;
    bool     prev_clk_obs        = false;
    uint64_t clk_obs_rises       = 0;

    TestHarness() {
        dut.rst_n              = 1;
        dut.spi_cs_n           = 1;
        dut.spi_sclk           = 0;
        dut.spi_mosi           = 0;
        dut.test_mode          = 0;
        dut.ref_clk            = 0;
        dut.bias_ready_async   = 0;
        dut.pre_ref_ready_async= 0;
        dut.hi_async           = 0;
        dut.lo_async           = 1;
        dut.pw_late_async      = 0;
        dut.sspd_active        = 0;
        dut.pll_fb_div_obs     = 0;
        dut.tx_word_clk        = 0;
        dut.tx_clock_good      = 1;
        dut.rx_word_clk        = 0;
        dut.rx_phys            = 0;
        dut.eval();
    }

    void eval_observe() {
        dut.eval();
        bool co = (dut.clk_obs_out != 0);
        if (co && !prev_clk_obs) clk_obs_rises++;
        prev_clk_obs = co;
    }

    // Advance simulation by dt_ps while ticking all enabled clocks cleanly
    void run_ps(uint64_t dt_ps) {
        uint64_t target = g_sim_ps + dt_ps;
        while (g_sim_ps < target) {
            uint64_t nxt = target;
            if (en_ref && next_ref < nxt) nxt = next_ref;
            if (en_txw && next_txw < nxt) nxt = next_txw;
            if (en_rxw && next_rxw < nxt) nxt = next_rxw;
            if (en_fb  && next_fb  < nxt) nxt = next_fb;
            g_sim_ps = nxt;

            bool rxw_fell = false;
            bool rxw_rose = false;
            bool ref_rose = false;

            if (en_ref && g_sim_ps == next_ref) {
                dut.ref_clk ^= 1;
                ref_rose = (dut.ref_clk != 0);
                next_ref += hp_ref;
            }
            if (en_txw && g_sim_ps == next_txw) {
                dut.tx_word_clk ^= 1;
                next_txw += hp_txw;
            }
            if (en_rxw && g_sim_ps == next_rxw) {
                dut.rx_word_clk ^= 1;
                rxw_rose = (dut.rx_word_clk != 0);
                rxw_fell = (dut.rx_word_clk == 0);
                next_rxw += hp_rxw;
            }
            if (en_fb && g_sim_ps == next_fb) {
                dut.pll_fb_div_obs ^= 1;
                next_fb += hp_fb;
            }

            if (ref_rose && pll_model_en) {
                dut.hi_async = (dut.vco_code > pll_target_code) ? 1 : 0;
                dut.lo_async = (dut.vco_code < pll_target_code) ? 1 : 0;
            }

            if (rxw_fell) {
                if (ext_loopback_en) {
                    uint64_t tx16 = dut.tx_capture_data & 0xFFFFULL;
                    chan_sr = (tx16 << 32) | (chan_sr >> 16);
                    uint32_t d16 = static_cast<uint32_t>((chan_sr >> ext_shift) & 0xFFFFULL);
                    if (ext_corrupt) d16 ^= 0xFFFFu;
                    uint32_t e16 = ext_cdr_stim ? d16 : 0u;
                    dut.rx_phys = (e16 << 16) | d16;
                } else if (ext_cdr_stim) {
                    dut.rx_phys = (0xAAAAu << 16) | 0xAAAAu;
                }
            }

            eval_observe();

            if (rxw_rose && dut.ber_err_pulse) {
                saw_ber_err_pulse = true;
                ber_err_high_rx_cyc++;
            }
        }
    }

    void reset_pulse(bool tm = false) {
        dut.test_mode = tm ? 1 : 0;
        dut.rst_n = 0;
        dut.spi_cs_n = 1;
        dut.spi_sclk = 0;
        dut.spi_mosi = 0;
        eval_observe();
        run_ps(40000);
        dut.rst_n = 1;
        eval_observe();
        run_ps(40000);
    }

    void start_all_clocks() {
        en_ref = en_txw = en_rxw = en_fb = true;
        next_ref = g_sim_ps + hp_ref;
        next_txw = g_sim_ps + hp_txw;
        next_rxw = g_sim_ps + hp_rxw;
        next_fb  = g_sim_ps + hp_fb;
    }

    void stop_all_clocks() {
        en_ref = en_txw = en_rxw = en_fb = false;
        dut.ref_clk = 0;
        dut.tx_word_clk = 0;
        dut.rx_word_clk = 0;
        dut.pll_fb_div_obs = 0;
        eval_observe();
    }

    // 40-bit SPI Mode-0 Transaction (CPOL=0, CPHA=0; 20 MHz -> 25 ns half-period)
    uint32_t spi_xfer(bool is_write, uint8_t addr, uint32_t wdata) {
        uint64_t tx40 = (uint64_t(is_write ? 1u : 0u) << 39) |
                        (uint64_t(addr & 0x7Fu) << 32) |
                        uint64_t(wdata);
        uint32_t rdata = 0;

        dut.spi_sclk = 0;
        dut.spi_cs_n = 0;
        dut.spi_mosi = (tx40 >> 39) & 1u;
        eval_observe();
        run_ps(25000);

        for (int i = 39; i >= 0; --i) {
            dut.spi_mosi = (tx40 >> i) & 1u;
            eval_observe();
            // Rising edge: slave samples MOSI, master samples MISO (for bits 31..0)
            dut.spi_sclk = 1;
            eval_observe();
            if (i < 32) {
                rdata = (rdata << 1) | (dut.spi_miso & 1u);
            }
            run_ps(25000);
            // Falling edge: slave shifts next MISO bit
            dut.spi_sclk = 0;
            eval_observe();
            run_ps(25000);
        }

        dut.spi_cs_n = 1;
        dut.spi_mosi = 0;
        eval_observe();
        run_ps(50000);
        return rdata;
    }

    void spi_write(uint8_t addr, uint32_t wdata) {
        (void)spi_xfer(true, addr, wdata);
    }

    uint32_t spi_read(uint8_t addr) {
        return spi_xfer(false, addr, 0);
    }

    struct BerSnap {
        uint64_t bits;
        uint32_t errs;
        uint16_t unlocks;
        uint16_t fifo_errs;
        int32_t  freq_q;
        int32_t  debt_q;
        uint32_t last_word;
        uint32_t rx_status;
    };

    BerSnap take_snapshot() {
        uint32_t ctrl = spi_read(0x07);
        uint32_t want_ack = ((ctrl >> 1) & 1u) ^ 1u;
        ctrl ^= (1u << 1); // toggle ber_snap_tog
        spi_write(0x07, ctrl);
        run_ps(100000); // wait ~15 rx_clk_div2 cycles
        uint32_t rx_st = 0;
        for (int tries = 0; tries < 10; ++tries) {
            rx_st = spi_read(0x09);
            if (((rx_st >> 19) & 1u) == want_ack) break;
            run_ps(50000);
        }
        if (((rx_st >> 19) & 1u) != want_ack) {
            std::fprintf(stderr, "FAIL: ber_snap_ack did not toggle! rx_st=0x%08x want=%u\n", rx_st, want_ack);
            std::exit(1);
        }
        BerSnap s{};
        uint32_t lo = spi_read(0x0A);
        uint32_t hi = spi_read(0x0B);
        s.bits      = (uint64_t(hi & 0x3FFu) << 32) | uint64_t(lo);
        s.errs      = spi_read(0x0C);
        uint32_t ev = spi_read(0x0D);
        s.unlocks   = ev & 0xFFFFu;
        s.fifo_errs = (ev >> 16) & 0xFFFFu;
        s.freq_q    = static_cast<int32_t>(spi_read(0x0E));
        s.debt_q    = static_cast<int32_t>(spi_read(0x0F));
        s.last_word = spi_read(0x10);
        s.rx_status = rx_st;
        return s;
    }

    void clear_ber_counters() {
        uint32_t ctrl = spi_read(0x07);
        ctrl ^= 1u; // toggle ber_clr_tog
        spi_write(0x07, ctrl);
        run_ps(100000);
    }
};

static void check_eq(const char* name, uint64_t got, uint64_t exp) {
    if (got != exp) {
        std::fprintf(stderr, "FAIL [%s]: got=0x%llx (%llu) expected=0x%llx (%llu)\n",
                     name, (unsigned long long)got, (unsigned long long)got,
                     (unsigned long long)exp, (unsigned long long)exp);
        std::exit(1);
    }
}

static uint8_t ref_decode_a(int c) {
    static const uint8_t t[8] = {0x01, 0x04, 0x04, 0x10, 0x10, 0x40, 0x40, 0x01};
    return t[c & 7];
}
static uint8_t ref_decode_b(int c) {
    static const uint8_t t[8] = {0x02, 0x02, 0x08, 0x08, 0x20, 0x20, 0x80, 0x80};
    return t[c & 7];
}
static uint8_t ref_decode_f(int c) {
    static const uint8_t t[16] = {
        0x00, 0x01, 0x03, 0x07, 0x0F, 0x1F, 0x3F, 0x7F,
        0xFF, 0x7F, 0x3F, 0x1F, 0x0F, 0x07, 0x03, 0x01
    };
    return t[c & 15];
}

} // namespace

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    TestHarness tb;

    // =========================================================================
    // TEST 1: PLL-Independent SPI R/W with ALL clocks STOPPED + Analog CSR defaults & writes
    // =========================================================================
    tb.stop_all_clocks();
    tb.reset_pulse(false);

    check_eq("CHIP_ID", tb.spi_read(0x00), 0x53455235u);
    check_eq("GLOBAL_CTRL_DEF", tb.spi_read(0x01), 0x0000001Bu);
    check_eq("PLL_CTRL_DEF",    tb.spi_read(0x02), (4u << 9) | (4u << 5) | (1u << 3));
    check_eq("PLL_ANALOG_DEF",  tb.spi_read(0x03), (16u << 7) | (1u << 4) | (1u << 2) | 1u);
    check_eq("TX_CTRL_DEF",     tb.spi_read(0x04), (19u << 8) | (3u << 4));
    check_eq("TX_USER_WORD_DEF",tb.spi_read(0x05), 0xB5E3B5E3u);
    check_eq("RX_CTRL_DEF",     tb.spi_read(0x06), (1u << 4) | (1u << 2));
    check_eq("BER_CTRL_DEF",    tb.spi_read(0x07), 0x00000004u);

    // Verify power-on analog pin defaults directly
    check_eq("def.ldo_en",       tb.dut.ldo_en,       1);
    check_eq("def.ana_rst_n",    tb.dut.ana_rst_n,    1);
    check_eq("def.atest_en",     tb.dut.atest_en,     0);
    check_eq("def.atest_sel",    tb.dut.atest_sel,    0);
    check_eq("def.rz_sel",       tb.dut.rz_sel,       1);
    check_eq("def.icp_sel",      tb.dut.icp_sel,      1);
    check_eq("def.dly_sel",      tb.dut.dly_sel,      1);
    check_eq("def.sspd_mode_en", tb.dut.sspd_mode_en, 0);
    check_eq("def.tx_sw",        tb.dut.tx_sw,        3);
    check_eq("def.tx_ei",        tb.dut.tx_ei,        0);
    check_eq("def.tx_ffe_en",    tb.dut.tx_ffe_en,    0);
    check_eq("def.tx_m",         tb.dut.tx_m,         19);
    check_eq("def.tx_f",         tb.dut.tx_f,         0);
    check_eq("def.rx_eq",        tb.dut.rx_eq,        1);

    // Write every analog CSR output with PLL completely OFF and verify pin outputs immediately!
    tb.spi_write(0x01, (1u << 11) | (5u << 8) | (2u << 5) | (0u << 4) | (0u << 3) | (1u << 2) | (1u << 1) | 1u);
    check_eq("wr.ldo_en",    tb.dut.ldo_en,    0);
    check_eq("wr.ana_rst_n", tb.dut.ana_rst_n, 0);
    check_eq("wr.atest_en",  tb.dut.atest_en,  1);
    check_eq("wr.atest_sel", tb.dut.atest_sel, 5);

    tb.spi_write(0x02, (1u << 28) | (0xABCu << 16) | (3u << 13) | (7u << 9) | (6u << 5) | (2u << 3));
    tb.spi_write(0x03, (1u << 13) | (1u << 12) | (25u << 7) | (1u << 6) | (3u << 4) | (2u << 2) | 3u);
    check_eq("wr.rz_sel",       tb.dut.rz_sel,       3);
    check_eq("wr.icp_sel",      tb.dut.icp_sel,      2);
    check_eq("wr.dly_sel",      tb.dut.dly_sel,      3);
    check_eq("wr.sspd_mode_en", tb.dut.sspd_mode_en, 1);
    check_eq("wr.vco_code_ovr", tb.dut.vco_code,     25);
    check_eq("wr.cp_en_ovr",    tb.dut.cp_en,        1);

    tb.dut.sspd_active = 1;
    tb.eval_observe();
    uint32_t pll_st_off = tb.spi_read(0x08);
    check_eq("off.sspd_active_rb", (pll_st_off >> 18) & 1u, 1);
    check_eq("off.vco_code_rb",    (pll_st_off >> 9) & 0x1Fu, 25);
    tb.dut.sspd_active = 0;

    tb.spi_write(0x04, (5u << 13) | (23u << 8) | (1u << 7) | (1u << 6) | (2u << 4));
    check_eq("wr.tx_sw",     tb.dut.tx_sw,     2);
    check_eq("wr.tx_ei",     tb.dut.tx_ei,     1);
    check_eq("wr.tx_ffe_en", tb.dut.tx_ffe_en, 1);
    check_eq("wr.tx_m",      tb.dut.tx_m,      23);
    check_eq("wr.tx_f",      tb.dut.tx_f,      5);

    tb.spi_write(0x06, (3u << 2));
    check_eq("wr.rx_eq",     tb.dut.rx_eq,     3);

    std::printf("PASS [1/8] PLL-off SPI R/W, CHIP_ID=0x53455235, all CSR defaults & analog pins verified!\n");

    // =========================================================================
    // TEST 2: PI Manual Override (ALL 64 codes 0..63, clocks OFF -> exact pi_step_commutator encoding!)
    // =========================================================================
    for (int code = 0; code < 64; ++code) {
        tb.spi_write(0x06, (uint32_t(code) << 8) | (1u << 7) | (1u << 4) | (1u << 2));
        check_eq("pi_ovr.phase_code", tb.dut.rx_phase_code, uint64_t(code));
        check_eq("pi_ovr.select_a",   tb.dut.rx_select_a,   ref_decode_a(code >> 3));
        check_eq("pi_ovr.select_b",   tb.dut.rx_select_b,   ref_decode_b(code >> 3));
        check_eq("pi_ovr.fine_b",     tb.dut.rx_fine_b,     ref_decode_f(code & 15));
    }
    // Check readback of overridden phase_code in RX_STATUS[17:12]
    check_eq("pi_ovr.status_rb", (tb.spi_read(0x09) >> 12) & 0x3Fu, 63);
    std::printf("PASS [2/8] PI Manual Override verified across all 64/64 codes (exact 1-hot + mirrored therm)!\n");

    // =========================================================================
    // TEST 3: Hardware test_mode=1 Autonomous 5G PRBS7 Bringup (ZERO SPI writes!)
    // =========================================================================
    tb.start_all_clocks();
    tb.ext_loopback_en = true;
    tb.ext_shift       = 7; // Arbitrary non-zero bit shift!
    tb.ext_corrupt     = false;
    tb.ext_cdr_stim    = false;
    tb.pll_model_en    = true;
    tb.pll_target_code = 18;
    tb.dut.bias_ready_async    = 1;
    tb.dut.pre_ref_ready_async = 1;
    tb.reset_pulse(true); // test_mode = 1, ZERO SPI commands!

    // Run until PLL locks (up to 100 us)
    bool locked = false;
    for (int step = 0; step < 1000; ++step) {
        tb.run_ps(100000); // 100 ns steps
        if (tb.dut.pll_lock_out && tb.dut.rx_align_out) {
            locked = true;
            break;
        }
    }
    if (!locked) {
        std::fprintf(stderr, "FAIL [3/8]: test_mode=1 did not lock! pll_lock=%u rx_align=%u vco=%u\n",
                     tb.dut.pll_lock_out, tb.dut.rx_align_out, tb.dut.vco_code);
        return 1;
    }
    check_eq("tm.vco_code",      tb.dut.vco_code,      18);
    check_eq("tm.sspd_vctrl_ok", tb.dut.sspd_vctrl_ok, 1);
    check_eq("tm.tx_sw",         tb.dut.tx_sw,         3);
    check_eq("tm.ber_err_pulse", tb.dut.ber_err_pulse, 0);

    // Now inspect via SPI readback (only snapshot toggle + RO reads)
    auto tm_snap = tb.take_snapshot();
    check_eq("tm.ber_locked",   (tm_snap.rx_status >> 18) & 1u, 1);
    check_eq("tm.tx_underrun",  (tm_snap.rx_status >> 7)  & 1u, 0);
    check_eq("tm.errs",         tm_snap.errs, 0);
    if (tm_snap.bits < 10000) {
        std::fprintf(stderr, "FAIL [3/8]: tm_snap.bits too small (%llu)\n", (unsigned long long)tm_snap.bits);
        return 1;
    }
    uint32_t tm_pll_st = tb.spi_read(0x08);
    check_eq("tm.pll_locked_st",   tm_pll_st & 1u, 1);
    check_eq("tm.sspd_vctrl_ok_st",(tm_pll_st >> 19) & 1u, 1);
    std::printf("PASS [3/8] test_mode=1 autonomous 5G PRBS7 bringup (0 SPI writes, shift=7): PLL locked code=18, BER locked bits=%llu errs=0!\n",
                (unsigned long long)tm_snap.bits);

    // =========================================================================
    // TEST 4: PRBS7, PRBS15, PRBS31 & USER_WORD Lock + Exact 1-Bit Error Injection + Burst Unlock + 42-bit Carry!
    // =========================================================================
    tb.reset_pulse(false); // test_mode = 0 -> full SPI control
    tb.ext_loopback_en = true;
    tb.ext_corrupt     = false;

    struct PatCase { const char* name; uint32_t tx_pat; uint32_t rx_pat; int shift; };
    const PatCase cases[] = {
        {"PRBS7",     1, 1, 3},
        {"PRBS15",    2, 2, 11},
        {"PRBS31",    3, 3, 19},
        {"USER_WORD", 7, 4, 0},
    };
    tb.spi_write(0x05, 0xCAFEBABEu); // custom non-symmetric 32-bit user word!

    for (const auto& c : cases) {
        tb.ext_shift = c.shift;
        tb.spi_write(0x04, (19u << 8) | (3u << 4) | (c.tx_pat << 1) | 1u); // tx_enable=1
        tb.spi_write(0x06, (c.rx_pat << 4) | (1u << 2));                   // rx_chk_pat_sel
        tb.run_ps(600000); // 600 ns -> self-sync locks in < 50 ns!

        // Clear counters while keeping lock!
        tb.clear_ber_counters();
        tb.saw_ber_err_pulse = false;
        tb.ber_err_high_rx_cyc = 0;

        tb.run_ps(1000000); // 1 us (~5000 bits @ 5 Gb/s)
        auto s0 = tb.take_snapshot();
        check_eq(c.name, (s0.rx_status >> 18) & 1u, 1);
        check_eq(c.name, s0.errs, 0);
        if (s0.bits < 3000 || (s0.bits & 31u) != 0) {
            std::fprintf(stderr, "FAIL [%s]: invalid bit count %llu\n", c.name, (unsigned long long)s0.bits);
            return 1;
        }
        if (tb.saw_ber_err_pulse) {
            std::fprintf(stderr, "FAIL [%s]: spurious ber_err_pulse during error-free run!\n", c.name);
            return 1;
        }

        // Inject EXACTLY 1 single bit error via TX_CTRL[16] (W1P)!
        tb.spi_write(0x04, (1u << 16) | (19u << 8) | (3u << 4) | (c.tx_pat << 1) | 1u);
        tb.run_ps(500000);
        auto s1 = tb.take_snapshot();
        check_eq((std::string(c.name) + ".inj1").c_str(), s1.errs, 1);
        if (!tb.saw_ber_err_pulse || tb.ber_err_high_rx_cyc < 20) {
            std::fprintf(stderr, "FAIL [%s]: ber_err_pulse not stretched properly (saw=%d rx_cyc=%llu)\n",
                         c.name, (int)tb.saw_ber_err_pulse, (unsigned long long)tb.ber_err_high_rx_cyc);
            return 1;
        }
        check_eq((std::string(c.name) + ".pulse_returned_low").c_str(), tb.dut.ber_err_pulse, 0);

        // Inject 3 more single bit errors -> total MUST equal 4!
        for (int k = 0; k < 3; ++k) {
            tb.spi_write(0x04, (1u << 16) | (19u << 8) | (3u << 4) | (c.tx_pat << 1) | 1u);
            tb.run_ps(300000);
        }
        auto s2 = tb.take_snapshot();
        check_eq((std::string(c.name) + ".inj4").c_str(), s2.errs, 4);
        std::printf("  - %-9s (shift=%2d): locked=1, bits=%llu, inj 1->%u, inj +3->%u, stretched_pulse=%llu rx_cyc OK\n",
                    c.name, c.shift, (unsigned long long)s2.bits, s1.errs, s2.errs,
                    (unsigned long long)tb.ber_err_high_rx_cyc);
    }

    // Burst unlock + auto re-lock test on PRBS31
    tb.ext_shift = 5;
    tb.spi_write(0x04, (19u << 8) | (3u << 4) | (3u << 1) | 1u);
    tb.spi_write(0x06, (3u << 4) | (1u << 2));
    tb.run_ps(500000);
    tb.clear_ber_counters();
    tb.ext_corrupt = true;
    tb.run_ps(200000); // > 20 words inverted -> forces burst loss-of-lock!
    tb.ext_corrupt = false;
    tb.run_ps(500000); // automatically re-acquires!
    auto sb = tb.take_snapshot();
    check_eq("burst.relocked", (sb.rx_status >> 18) & 1u, 1);
    if (sb.unlocks < 1) {
        std::fprintf(stderr, "FAIL [4/8]: unlock_cnt did not increment on burst corruption!\n");
        return 1;
    }

    // 42-bit counter carry check across 16-bit word_lo rollover (> 65,536 words = 2,097,152 bits!)
    tb.clear_ber_counters();
    tb.run_ps(430000000ULL); // 430 us -> ~67,187 words = ~2,150,000 bits -> word_hi increments 0 -> 1!
    auto sc = tb.take_snapshot();
    check_eq("carry.errs", sc.errs, 0);
    if (sc.bits < 2100000ULL || (sc.bits & 31ULL) != 0) {
        std::fprintf(stderr, "FAIL [4/8]: 42-bit word_lo->word_hi carry check failed! bits=%llu\n",
                     (unsigned long long)sc.bits);
        return 1;
    }
    std::printf("PASS [4/8] PRBS7/15/31/USER_WORD exact 1:1 error counting, burst unlock/relock (unlocks=%u), & 42-bit rollover (bits=%llu, errs=0)!\n",
                sb.unlocks, (unsigned long long)sc.bits);

    // =========================================================================
    // TEST 5: Digital Near-End Loopback (dig_loopback_en=1, external rx_phys = GARBAGE!) + CDR Telemetry Snap
    // =========================================================================
    tb.ext_loopback_en = false;
    tb.dut.rx_phys = 0xDEADBEEFu; // garbage on analog RX pins!
    tb.spi_write(0x01, 0x0000001Fu); // dig_loopback_en = 1 (bit 2), soft_rst_n=1, arst_n=1, ldo_en=1, ana_rst_n=1
    tb.spi_write(0x04, (19u << 8) | (3u << 4) | (3u << 1) | 1u); // PRBS31
    tb.spi_write(0x06, (3u << 4) | (1u << 2));                   // PRBS31 checker
    tb.run_ps(600000);
    tb.clear_ber_counters();
    tb.run_ps(1000000);
    auto slb0 = tb.take_snapshot();
    check_eq("dig_lb.locked", (slb0.rx_status >> 18) & 1u, 1);
    check_eq("dig_lb.errs0",  slb0.errs, 0);
    if (slb0.last_word == 0xDEADBEEFu || slb0.last_word == 0u) {
        std::fprintf(stderr, "FAIL [5/8]: dig_loopback RX_LAST_WORD looks wrong (0x%08x)!\n", slb0.last_word);
        return 1;
    }
    // Inject 1 error in digital loopback!
    tb.spi_write(0x04, (1u << 16) | (19u << 8) | (3u << 4) | (3u << 1) | 1u);
    tb.run_ps(500000);
    auto slb1 = tb.take_snapshot();
    check_eq("dig_lb.inj1", slb1.errs, 1);

    // Also verify CDR frequency/debt telemetry snapshot via SPI when CDR tracks late edges!
    tb.spi_write(0x01, 0x0000001Bu); // dig_loopback_en = 0
    tb.ext_cdr_stim = true;
    tb.spi_write(0x06, (1u << 4) | (1u << 2) | 1u); // rx_cdr_enable=1
    tb.run_ps(2000000); // 2 us
    auto scdr = tb.take_snapshot();
    if (scdr.freq_q <= 0 || (((scdr.rx_status >> 12) & 0x3Fu) == 0)) {
        std::fprintf(stderr, "FAIL [5/8]: CDR telemetry snap did not track! freq_q=%d debt_q=%d ph=%u\n",
                     scdr.freq_q, scdr.debt_q, (scdr.rx_status >> 12) & 0x3Fu);
        return 1;
    }
    tb.ext_cdr_stim = false;
    std::printf("PASS [5/8] Digital near-end loopback (0 errs, inj=1, last_word=0x%08x) + CDR telemetry snap (freq=%d, debt=%d)!\n",
                slb0.last_word, scdr.freq_q, scdr.debt_q);

    // =========================================================================
    // TEST 6: TX Compliance Clock Patterns (IDLE A55A, CLK2 AAAA, CLK4 CCCC, CLK8 F0F0)
    // =========================================================================
    struct ClkPat { const char* name; uint32_t sel; uint16_t exp16; };
    const ClkPat cpats[] = {
        {"IDLE", 0, 0xA55Au},
        {"CLK2", 4, 0xAAAAu},
        {"CLK4", 5, 0xCCCCu},
        {"CLK8", 6, 0xF0F0u},
    };
    for (const auto& cp : cpats) {
        tb.spi_write(0x04, (19u << 8) | (3u << 4) | (cp.sel << 1) | 1u);
        tb.run_ps(400000);
        check_eq(cp.name, tb.dut.tx_capture_data, cp.exp16);
    }
    std::printf("PASS [6/8] TX compliance patterns (IDLE=A55A, CLK2=AAAA, CLK4=CCCC, CLK8=F0F0) verified!\n");

    // =========================================================================
    // TEST 7: clk_obs_out on ALL 4 clock sources (distinct /16 frequencies!) + Silence (sel=4)
    // =========================================================================
    // Use 4 distinct frequencies so any mis-mux fails immediately:
    //   ref_clk = 250 MHz (hp=2000) -> /16 = 15.625 MHz -> ~156 rises in 10 us
    //   tx_word = 312.5 MHz (hp=1600) -> /16 = 19.53 MHz -> ~195 rises in 10 us
    //   rx_word = 285.7 MHz (hp=1750) -> /16 = 17.86 MHz -> ~178 rises in 10 us
    //   fb_div  = 200.0 MHz (hp=2500) -> /16 = 12.50 MHz -> ~125 rises in 10 us
    tb.hp_ref = 2000;
    tb.hp_txw = 1600;
    tb.hp_rxw = 1750;
    tb.hp_fb  = 2500;
    tb.start_all_clocks();

    struct ObsCase { const char* name; uint32_t sel; uint64_t min_r; uint64_t max_r; };
    const ObsCase ocases[] = {
        {"obs.ref_clk",        0, 152, 160},
        {"obs.tx_word_clk",    1, 191, 199},
        {"obs.rx_word_clk",    2, 174, 182},
        {"obs.pll_fb_div_obs", 3, 121, 129},
        {"obs.silenced",       4,   0,   0},
    };
    for (const auto& oc : ocases) {
        tb.spi_write(0x01, (oc.sel << 5) | 0x1Bu);
        tb.run_ps(200000);
        tb.clk_obs_rises = 0;
        tb.run_ps(10000000ULL); // 10 us measurement window
        if (tb.clk_obs_rises < oc.min_r || tb.clk_obs_rises > oc.max_r) {
            std::fprintf(stderr, "FAIL [7/8 %s]: rises=%llu expected [%llu..%llu]\n",
                         oc.name, (unsigned long long)tb.clk_obs_rises,
                         (unsigned long long)oc.min_r, (unsigned long long)oc.max_r);
            return 1;
        }
    }
    std::printf("PASS [7/8] clk_obs_out /16 verified on all 4 distinct clock sources + quiet mode!\n");

    // =========================================================================
    // TEST 8: Soft Reset (GLOBAL_CTRL[0]=0->1) preserves SPI CSRs while resetting core cleanly!
    // =========================================================================
    tb.spi_write(0x05, 0x12345678u);
    tb.spi_write(0x01, 0x0000001Au); // soft_rst_n = 0
    tb.run_ps(200000);
    check_eq("softrst.csr_preserved", tb.spi_read(0x05), 0x12345678u);
    check_eq("softrst.ber_cleared",   tb.dut.rx_align_out, 0);
    tb.spi_write(0x01, 0x0000001Fu); // soft_rst_n = 1, dig_loopback_en = 1
    tb.hp_rxw = 1600;
    tb.spi_write(0x04, (19u << 8) | (3u << 4) | (1u << 1) | 1u); // PRBS7
    tb.spi_write(0x06, (1u << 4) | (1u << 2));                   // PRBS7 checker
    tb.run_ps(600000);
    auto ssr = tb.take_snapshot();
    check_eq("softrst.recovered_lock", (ssr.rx_status >> 18) & 1u, 1);
    check_eq("softrst.recovered_errs", ssr.errs, 0);
    std::printf("PASS [8/8] Soft reset preserves SPI CSRs and cleanly recovers 5G PRBS7 link!\n");

    std::printf("\nALL 8/8 TEST-CHIP FUNCTIONAL REGRESSION GATES PASSED for serdes_digital_top_v4_testchip!\n");
    return 0;
}
