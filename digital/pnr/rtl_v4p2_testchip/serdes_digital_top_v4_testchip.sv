// Test-Chip Digital Top Macro (`serdes_digital_top_v4_testchip`, variant `v4p2_testchip`)
// for SKY130A 5.0 Gb/s QFN-48 SerDes Tapeout Test Vehicle.
//
// Wraps unmodified verified `serdes_digital_top_v4` (`digital/pnr/rtl_v4_32b/*.sv`) with:
//   1. PLL-independent 4-Wire SPI Mode-0 Slave + 32-bit CSR Bank (`spi_csr_slave`, <= 20 MHz)
//   2. TX 32-bit parallel PRBS7/15/31 / Clock / User pattern generator (`prbs32_gen`, internal /2 host_clk)
//   3. RX 32-bit self-synchronizing PRBS7/15/31 / User checker + 42-bit BER & atomic snapshot (`prbs32_chk_ber42`)
//   4. Digital near-end loopback (`dig_loopback_en`) + /16 clock observation mux (`clk_obs_out`)
//   5. Hardware `test_mode=1` autonomous 5G PRBS7 bringup strap (zero SPI programming required!)
//   6. Exact 1:1 RX South pin contract (`rx_phys[31:0], rx_word_clk`), TX South-West, RX PI West-Lower,
//      PLL Analog West-Mid, Static Analog CSR West-Upper/SW/SE, and 10 QFN-48 Padring pins on North!
module serdes_digital_top_v4_testchip #(
    // Pass-through parameters for serdes_digital_top_v4 (allow fast simulation overrides in testbench!)
    parameter integer PLL_PRECHARGE_CYCLES       = 128,
    parameter integer PLL_SETTLE_CYCLES          = 512,
    parameter integer PLL_SAMPLE_DIV             = 16,
    parameter integer PLL_PERSIST                = 8,
    parameter integer PLL_HOLD_CYCLES            = 2048,
    parameter integer PLL_WINDOW                 = 32,
    parameter integer PLL_GOOD_WINDOWS           = 4,
    parameter integer PLL_BAD_WINDOWS            = 2,
    parameter integer PLL_QUALITY_TIMEOUT_CYCLES = 256,
    parameter integer PLL_WAIT_TIMEOUT_CYCLES    = 65536,
    parameter integer PLL_CODE_BITS              = 5,
    parameter integer PLL_ACQ_TIMEOUT_CYCLES     = 1024 * (2**PLL_CODE_BITS),
    parameter [15:0]  TX_IDLE_WORD               = 16'hA55A,
    parameter integer TX_WARMUP_FALLS            = 1,
    parameter integer TX_FIFO_ADDR_BITS          = 3,
    parameter [15:0]  RX_TRAIN_WORD              = 16'hb5e3,
    parameter integer RX_TRAIN_HITS              = 4,
    parameter integer RX_FIFO_ADDR_BITS          = 3
) (
    // -------------------------------------------------------------------------
    // NORTH: 10 External QFN-48 Padring Pins
    // -------------------------------------------------------------------------
    input  wire       rst_n,
    input  wire       spi_cs_n,
    input  wire       spi_sclk,
    input  wire       spi_mosi,
    output wire       spi_miso,
    input  wire       test_mode,
    output wire       clk_obs_out,
    output wire       pll_lock_out,
    output wire       rx_align_out,
    output wire       ber_err_pulse,

    // -------------------------------------------------------------------------
    // WEST-MID: 23 PLL Analog Interface Pins (EXACT v4p1 coordinates!)
    // -------------------------------------------------------------------------
    input  wire       ref_clk,
    input  wire       bias_ready_async,
    input  wire       pre_ref_ready_async,
    input  wire       hi_async,
    input  wire       lo_async,
    input  wire       pw_late_async,
    output wire       precharge_en,
    output wire       pfd_rst_b,
    output wire       cp_en,
    output wire       pll_pw_clr_b,
    output wire [4:0] vco_code,
    output wire [7:0] switches,

    // -------------------------------------------------------------------------
    // WEST-UPPER: 24 Analog CSR, PLL Monitor DAC, SSPD, LDO, ATEST & FB Obs Pins
    // -------------------------------------------------------------------------
    output wire [3:0] pll_lo_code,
    output wire [3:0] pll_hi_code,
    output wire [1:0] rz_sel,
    output wire [1:0] icp_sel,
    output wire [1:0] dly_sel,
    output wire       sspd_mode_en,
    output wire       sspd_vctrl_ok,
    input  wire       sspd_active,
    output wire       ldo_en,
    output wire       atest_en,
    output wire [2:0] atest_sel,
    output wire       ana_rst_n,
    input  wire       pll_fb_div_obs,

    // -------------------------------------------------------------------------
    // WEST-LOWER: 30 RX PI Control Pins (EXACT v4p1 coordinates!)
    // -------------------------------------------------------------------------
    output wire [7:0] rx_select_a,
    output wire [7:0] rx_select_b,
    output wire [7:0] rx_fine_b,
    output wire [5:0] rx_phase_code,

    // -------------------------------------------------------------------------
    // SOUTH-WEST: 21 TX Serializer Pins + 12 TX v6 R2 Static Config Pins
    // -------------------------------------------------------------------------
    input  wire       tx_word_clk,
    input  wire       tx_clock_good,
    output wire [15:0] tx_capture_data,
    output wire       tx_capture_valid,
    output wire       tx_a_valid,
    output wire       tx_b_valid,
    output wire [1:0] tx_sw,
    output wire       tx_ei,
    output wire       tx_ffe_en,
    output wire [4:0] tx_m,
    output wire [2:0] tx_f,

    // -------------------------------------------------------------------------
    // SOUTH-MID-EAST: 33 RX Analog Data/Edge/Clock Pins (EXACT 1:1 v4p1 X-coords!)
    // -------------------------------------------------------------------------
    input  wire       rx_word_clk,
    input  wire [31:0] rx_phys,

    // -------------------------------------------------------------------------
    // SOUTH-EAST: 2 RX CTLE Static Equalizer Pins
    // -------------------------------------------------------------------------
    output wire [1:0] rx_eq
);
    // =========================================================================
    // 1. CSR Wires & Reset Composition
    // =========================================================================
    wire        csr_soft_rst_n;
    wire        csr_arst_n_csr;
    wire        csr_dig_loopback_en;
    wire        csr_ana_rst_n_ovr;
    wire [2:0]  csr_clk_obs_sel;
    wire        csr_pll_enable;
    wire        csr_pll_start;
    wire        csr_pll_abort;
    wire [1:0]  csr_pll_tclass;
    wire [3:0]  csr_pll_lo_run;
    wire [3:0]  csr_pll_hi_run;
    wire [2:0]  csr_pll_stop_sel;
    wire [11:0] csr_pll_stop_code;
    wire        csr_vco_code_ovr_en;
    wire [4:0]  csr_vco_code_ovr;
    wire        csr_cp_en_ovr_en;
    wire        csr_cp_en_ovr_val;
    wire        csr_tx_enable;
    wire [2:0]  csr_tx_pat_sel;
    wire        csr_tx_err_inj_tog;
    wire [31:0] csr_tx_user_word;
    wire        csr_rx_cdr_enable;
    wire        csr_rx_training_enable;
    wire [2:0]  csr_rx_chk_pat_sel;
    wire        csr_pi_ovr_en;
    wire [5:0]  csr_pi_ovr_code;
    wire        csr_ber_clr_tog;
    wire        csr_ber_snap_tog;
    wire        csr_ber_en;

    // Reset gating: SPI CSR resets ONLY on hardware rst_n; core/analog allow CSR soft-reset overrides
    wire core_rst_n  = rst_n & csr_soft_rst_n;
    wire core_arst_n = rst_n & csr_soft_rst_n & csr_arst_n_csr;
    assign ana_rst_n = rst_n & csr_ana_rst_n_ovr;

    // =========================================================================
    // 2. Internal Free-Running /2 Host Clock (from tx_word_clk, 156.25 MHz @ 5G)
    //    Dedicated pure clock-only tc_host_div2_q -> tc_host_clk (zero logic sinks!)
    // =========================================================================
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_txw_rst_s0, tc_txw_rst_s1;
    always @(posedge tx_word_clk or negedge rst_n) begin
        if (!rst_n) begin
            tc_txw_rst_s0 <= 1'b0;
            tc_txw_rst_s1 <= 1'b0;
        end else begin
            tc_txw_rst_s0 <= 1'b1;
            tc_txw_rst_s1 <= tc_txw_rst_s0;
        end
    end

    (* keep = "true" *) reg tc_host_div2_q;
    (* keep = "true" *) reg tc_host_phase_q;
    reg [3:0] obs_tx_cnt;
    always @(posedge tx_word_clk or negedge tc_txw_rst_s1) begin
        if (!tc_txw_rst_s1) begin
            tc_host_div2_q  <= 1'b0;
            tc_host_phase_q <= 1'b0;
            obs_tx_cnt      <= 4'd0;
        end else begin
            tc_host_div2_q  <= ~tc_host_phase_q;
            tc_host_phase_q <= ~tc_host_phase_q;
            obs_tx_cnt      <= obs_tx_cnt + 4'd1;
        end
    end
    (* keep = "true" *) wire tc_host_clk = tc_host_div2_q;

    // =========================================================================
    // 3. ref_clk Synchronizers (pll_start, sspd_vctrl_ok) & /16 Clock Obs Dividers
    // =========================================================================
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_ref_rst_s0, tc_ref_rst_s1;
    always @(posedge ref_clk or negedge rst_n) begin
        if (!rst_n) begin
            tc_ref_rst_s0 <= 1'b0;
            tc_ref_rst_s1 <= 1'b0;
        end else begin
            tc_ref_rst_s0 <= 1'b1;
            tc_ref_rst_s1 <= tc_ref_rst_s0;
        end
    end

    // Strict D-C1 2-FF syncs into ref_clk for pll_start and Vctrl window monitors (hi/lo)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_pll_start_s0, tc_pll_start_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_hi_s0, tc_hi_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_lo_s0, tc_lo_s1;
    reg       sspd_vctrl_ok_q;
    reg [3:0] obs_ref_cnt;
    always @(posedge ref_clk or negedge tc_ref_rst_s1) begin
        if (!tc_ref_rst_s1) begin
            tc_pll_start_s0 <= 1'b0;
            tc_pll_start_s1 <= 1'b0;
            tc_hi_s0        <= 1'b0;
            tc_hi_s1        <= 1'b0;
            tc_lo_s0        <= 1'b0;
            tc_lo_s1        <= 1'b0;
            sspd_vctrl_ok_q <= 1'b0;
            obs_ref_cnt     <= 4'd0;
        end else begin
            tc_pll_start_s0 <= csr_pll_start;
            tc_pll_start_s1 <= tc_pll_start_s0;
            tc_hi_s0        <= hi_async;
            tc_hi_s1        <= tc_hi_s0;
            tc_lo_s0        <= lo_async;
            tc_lo_s1        <= tc_lo_s0;
            sspd_vctrl_ok_q <= !tc_hi_s1 && !tc_lo_s1;
            obs_ref_cnt     <= obs_ref_cnt + 4'd1;
        end
    end
    assign sspd_vctrl_ok = sspd_vctrl_ok_q;

    // /16 divider on rx_word_clk (independent of soft reset!)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_obs_rx_rst_s0, tc_obs_rx_rst_s1;
    always @(posedge rx_word_clk or negedge rst_n) begin
        if (!rst_n) begin
            tc_obs_rx_rst_s0 <= 1'b0;
            tc_obs_rx_rst_s1 <= 1'b0;
        end else begin
            tc_obs_rx_rst_s0 <= 1'b1;
            tc_obs_rx_rst_s1 <= tc_obs_rx_rst_s0;
        end
    end
    reg [3:0] obs_rx_cnt;
    always @(posedge rx_word_clk or negedge tc_obs_rx_rst_s1) begin
        if (!tc_obs_rx_rst_s1) obs_rx_cnt <= 4'd0;
        else                   obs_rx_cnt <= obs_rx_cnt + 4'd1;
    end

    // /16 divider on pll_fb_div_obs (250 MHz -> 15.625 MHz)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_fb_rst_s0, tc_fb_rst_s1;
    always @(posedge pll_fb_div_obs or negedge rst_n) begin
        if (!rst_n) begin
            tc_fb_rst_s0 <= 1'b0;
            tc_fb_rst_s1 <= 1'b0;
        end else begin
            tc_fb_rst_s0 <= 1'b1;
            tc_fb_rst_s1 <= tc_fb_rst_s0;
        end
    end
    reg [3:0] obs_fb_cnt;
    always @(posedge pll_fb_div_obs or negedge tc_fb_rst_s1) begin
        if (!tc_fb_rst_s1) obs_fb_cnt <= 4'd0;
        else               obs_fb_cnt <= obs_fb_cnt + 4'd1;
    end

    // 4-source /16 clock observation mux (sel[2]==1 silences output cleanly to 0!)
    reg clk_obs_mux;
    always @* begin
        if (csr_clk_obs_sel[2]) begin
            clk_obs_mux = 1'b0;
        end else begin
            case (csr_clk_obs_sel[1:0])
                2'd0: clk_obs_mux = obs_ref_cnt[3];
                2'd1: clk_obs_mux = obs_tx_cnt[3];
                2'd2: clk_obs_mux = obs_rx_cnt[3];
                2'd3: clk_obs_mux = obs_fb_cnt[3];
            endcase
        end
    end
    assign clk_obs_out = clk_obs_mux;

    // =========================================================================
    // 4. TX 32-bit Parallel PRBS / Pattern Generator (tc_host_clk)
    // =========================================================================
    wire        gen_tx_valid;
    wire [31:0] gen_tx_data;
    wire        core_tx_word_ready;
    wire        core_tx_underrun;

    prbs32_gen u_prbs_gen (
        .clk                 (tc_host_clk),
        .core_rst_n          (core_rst_n),
        .tx_enable_async     (csr_tx_enable),
        .tx_pat_sel          (csr_tx_pat_sel),
        .tx_user_word        (csr_tx_user_word),
        .tx_err_inj_tog_async(csr_tx_err_inj_tog),
        .out_ready           (core_tx_word_ready),
        .out_valid           (gen_tx_valid),
        .out_data            (gen_tx_data)
    );

    // =========================================================================
    // 5. RX Loopback Mux & Lightweight 16->32 Data Packer (rx_word_clk -> tc_rx_clk_div2)
    //    1-stage tx_word_clk shadow register isolates South-West TX output FFs from
    //    cross-chip loopback routing (keeps tx_capture_data cap < 0.025 pF -> >+0.5 ns)!
    // =========================================================================
    (* keep = "true" *) reg [15:0] tx_lb_pipe;
    always @(posedge tx_word_clk) begin
        tx_lb_pipe <= tx_capture_data;
    end

    wire [31:0] rx_phys_to_core;
    (* keep = "true" *) wire tc_rx_clk_div2;
    wire        tc_rx_valid;
    wire [31:0] tc_rx_data32;

    tc_rx_pack u_tc_rx_pack (
        .rx_word_clk          (rx_word_clk),
        .rst_n                (rst_n),
        .core_rst_n           (core_rst_n),
        .dig_loopback_en_async(csr_dig_loopback_en),
        .rx_phys_in           (rx_phys),
        .tx_loopback_data     (tx_lb_pipe),
        .rx_phys_to_core      (rx_phys_to_core),
        .tc_rx_clk_div2       (tc_rx_clk_div2),
        .tc_rx_valid          (tc_rx_valid),
        .tc_rx_data32         (tc_rx_data32)
    );

    // =========================================================================
    // 6. Unmodified Verified `serdes_digital_top_v4` Core Instance!
    // =========================================================================
    wire        core_cp_en;
    wire [4:0]  core_vco_code;
    wire        core_pll_locked;
    wire        core_pll_busy;
    wire        core_pll_fault;
    wire [2:0]  core_pll_state_id;
    wire [2:0]  core_pll_fault_code;
    wire        core_pll_coarse_busy;
    wire        core_pll_coarse_done;
    wire        core_pll_fast_end;
    wire        core_pll_slow_end;

    wire [5:0]  core_rx_phase_code;
    wire [7:0]  core_rx_select_a;
    wire [7:0]  core_rx_select_b;
    wire [7:0]  core_rx_fine_b;

    /* verilator lint_off UNUSED */
    wire [31:0] core_host_data_unused;
    wire        core_host_valid_unused;
    wire        core_rx_cdr_phase_applied_unused;
    /* verilator lint_on UNUSED */
    wire        core_host_online;
    wire        core_host_error;
    wire        core_rx_word_online;
    wire        core_rx_aligned;
    wire [3:0]  core_rx_offset;
    wire        core_rx_cdr_locked;
    wire        core_rx_cdr_holdover;
    wire        core_rx_cdr_range_limited;
    wire signed [16:0] core_rx_cdr_frequency_q;
    wire signed [22:0] core_rx_cdr_phase_debt_q;

    serdes_digital_top_v4 #(
        .PLL_PRECHARGE_CYCLES      (PLL_PRECHARGE_CYCLES),
        .PLL_SETTLE_CYCLES         (PLL_SETTLE_CYCLES),
        .PLL_SAMPLE_DIV            (PLL_SAMPLE_DIV),
        .PLL_PERSIST               (PLL_PERSIST),
        .PLL_HOLD_CYCLES           (PLL_HOLD_CYCLES),
        .PLL_WINDOW                (PLL_WINDOW),
        .PLL_GOOD_WINDOWS          (PLL_GOOD_WINDOWS),
        .PLL_BAD_WINDOWS           (PLL_BAD_WINDOWS),
        .PLL_QUALITY_TIMEOUT_CYCLES(PLL_QUALITY_TIMEOUT_CYCLES),
        .PLL_WAIT_TIMEOUT_CYCLES   (PLL_WAIT_TIMEOUT_CYCLES),
        .PLL_CODE_BITS             (PLL_CODE_BITS),
        .PLL_ACQ_TIMEOUT_CYCLES    (PLL_ACQ_TIMEOUT_CYCLES),
        .TX_IDLE_WORD              (TX_IDLE_WORD),
        .TX_WARMUP_FALLS           (TX_WARMUP_FALLS),
        .TX_FIFO_ADDR_BITS         (TX_FIFO_ADDR_BITS),
        .RX_TRAIN_WORD             (RX_TRAIN_WORD),
        .RX_TRAIN_HITS             (RX_TRAIN_HITS),
        .RX_FIFO_ADDR_BITS         (RX_FIFO_ADDR_BITS)
    ) u_core (
        .rst_n               (core_rst_n),
        .arst_n              (core_arst_n),
        // PLL analog
        .ref_clk             (ref_clk),
        .bias_ready_async    (bias_ready_async),
        .pre_ref_ready_async (pre_ref_ready_async),
        .hi_async            (hi_async),
        .lo_async            (lo_async),
        .pw_late_async       (pw_late_async),
        .precharge_en        (precharge_en),
        .pfd_rst_b           (pfd_rst_b),
        .cp_en               (core_cp_en),
        .pll_pw_clr_b        (pll_pw_clr_b),
        .vco_code            (core_vco_code),
        .switches            (switches),
        // PLL control & status
        .pll_enable          (csr_pll_enable),
        .pll_start           (tc_pll_start_s1),
        .pll_abort_async     (csr_pll_abort),
        .pll_tclass          (csr_pll_tclass),
        .pll_lo_run          (csr_pll_lo_run),
        .pll_hi_run          (csr_pll_hi_run),
        .pll_stop_code       (csr_pll_stop_code),
        .pll_stop_sel        (csr_pll_stop_sel),
        .pll_locked          (core_pll_locked),
        .pll_busy            (core_pll_busy),
        .pll_fault           (core_pll_fault),
        .pll_state_id        (core_pll_state_id),
        .pll_fault_code      (core_pll_fault_code),
        .pll_lo_code         (pll_lo_code),
        .pll_hi_code         (pll_hi_code),
        .pll_coarse_busy     (core_pll_coarse_busy),
        .pll_coarse_done     (core_pll_coarse_done),
        .pll_fast_end        (core_pll_fast_end),
        .pll_slow_end        (core_pll_slow_end),
        // TX analog & 32b ingress
        .tx_word_clk         (tx_word_clk),
        .tx_clock_good       (tx_clock_good),
        .tx_capture_data     (tx_capture_data),
        .tx_capture_valid    (tx_capture_valid),
        .tx_a_valid          (tx_a_valid),
        .tx_b_valid          (tx_b_valid),
        .tx_enable           (csr_tx_enable),
        .tx_in_valid         (gen_tx_valid),
        .tx_in_data          (gen_tx_data),
        .tx_word_ready       (core_tx_word_ready),
        .tx_underrun         (core_tx_underrun),
        // RX analog & PI
        .rx_word_clk         (rx_word_clk),
        .rx_phys             (rx_phys_to_core),
        .rx_phase_code       (core_rx_phase_code),
        .rx_select_a         (core_rx_select_a),
        .rx_select_b         (core_rx_select_b),
        .rx_fine_b           (core_rx_fine_b),
        // RX host FIFO & aligner
        .host_clk            (tc_host_clk),
        .host_ready          (1'b1),
        .host_data           (core_host_data_unused),
        .host_valid          (core_host_valid_unused),
        .host_online         (core_host_online),
        .host_error          (core_host_error),
        .rx_training_enable  (csr_rx_training_enable),
        .rx_word_online      (core_rx_word_online),
        .rx_aligned          (core_rx_aligned),
        .rx_offset           (core_rx_offset),
        // RX CDR
        .rx_cdr_enable       (csr_rx_cdr_enable),
        .rx_cdr_locked       (core_rx_cdr_locked),
        .rx_cdr_holdover     (core_rx_cdr_holdover),
        .rx_cdr_range_limited(core_rx_cdr_range_limited),
        .rx_cdr_phase_applied(core_rx_cdr_phase_applied_unused),
        .rx_cdr_frequency_q  (core_rx_cdr_frequency_q),
        .rx_cdr_phase_debt_q (core_rx_cdr_phase_debt_q)
    );

    // =========================================================================
    // 7. PLL & PI Manual Overrides (exact pi_step_commutator encoding, works w/ PLL OFF!)
    // =========================================================================
    assign vco_code     = csr_vco_code_ovr_en ? csr_vco_code_ovr  : core_vco_code;
    assign cp_en        = csr_cp_en_ovr_en    ? csr_cp_en_ovr_val : core_cp_en;
    assign pll_lock_out = core_pll_locked;

    function automatic [7:0] pi_decode_a(input [2:0] c);
        case (c)
            3'd0: pi_decode_a = 8'b0000_0001;
            3'd1: pi_decode_a = 8'b0000_0100;
            3'd2: pi_decode_a = 8'b0000_0100;
            3'd3: pi_decode_a = 8'b0001_0000;
            3'd4: pi_decode_a = 8'b0001_0000;
            3'd5: pi_decode_a = 8'b0100_0000;
            3'd6: pi_decode_a = 8'b0100_0000;
            3'd7: pi_decode_a = 8'b0000_0001;
        endcase
    endfunction

    function automatic [7:0] pi_decode_b(input [2:0] c);
        case (c)
            3'd0: pi_decode_b = 8'b0000_0010;
            3'd1: pi_decode_b = 8'b0000_0010;
            3'd2: pi_decode_b = 8'b0000_1000;
            3'd3: pi_decode_b = 8'b0000_1000;
            3'd4: pi_decode_b = 8'b0010_0000;
            3'd5: pi_decode_b = 8'b0010_0000;
            3'd6: pi_decode_b = 8'b1000_0000;
            3'd7: pi_decode_b = 8'b1000_0000;
        endcase
    endfunction

    function automatic [7:0] pi_decode_f(input [3:0] c);
        case (c)
            4'd0:  pi_decode_f = 8'b0000_0000;
            4'd1:  pi_decode_f = 8'b0000_0001;
            4'd2:  pi_decode_f = 8'b0000_0011;
            4'd3:  pi_decode_f = 8'b0000_0111;
            4'd4:  pi_decode_f = 8'b0000_1111;
            4'd5:  pi_decode_f = 8'b0001_1111;
            4'd6:  pi_decode_f = 8'b0011_1111;
            4'd7:  pi_decode_f = 8'b0111_1111;
            4'd8:  pi_decode_f = 8'b1111_1111;
            4'd9:  pi_decode_f = 8'b0111_1111;
            4'd10: pi_decode_f = 8'b0011_1111;
            4'd11: pi_decode_f = 8'b0001_1111;
            4'd12: pi_decode_f = 8'b0000_1111;
            4'd13: pi_decode_f = 8'b0000_0111;
            4'd14: pi_decode_f = 8'b0000_0011;
            4'd15: pi_decode_f = 8'b0000_0001;
        endcase
    endfunction

    assign rx_phase_code = csr_pi_ovr_en ? csr_pi_ovr_code                  : core_rx_phase_code;
    assign rx_select_a   = csr_pi_ovr_en ? pi_decode_a(csr_pi_ovr_code[5:3]): core_rx_select_a;
    assign rx_select_b   = csr_pi_ovr_en ? pi_decode_b(csr_pi_ovr_code[5:3]): core_rx_select_b;
    assign rx_fine_b     = csr_pi_ovr_en ? pi_decode_f(csr_pi_ovr_code[3:0]): core_rx_fine_b;

    // =========================================================================
    // 8. RX Self-Synchronizing 32-bit PRBS Checker + 42-bit BER & Atomic Snapshot
    // =========================================================================
    wire               ber_locked;
    wire               ber_snap_ack;
    wire               snap_valid;
    wire               snap_en_word;
    wire               snap_en_err;
    wire               snap_en_evt;
    wire               snap_en_cdr;
    wire               snap_en_rxw;
    wire [36:0]        live_word_cnt;
    wire [31:0]        live_err_cnt;
    wire [15:0]        live_unlock_cnt;
    wire [15:0]        live_fifo_err_cnt;
    wire [31:0]        live_rx_word;
    wire [36:0]        snap_word_q;
    wire [41:0]        snap_bit_cnt = {snap_word_q, 5'd0};
    wire [31:0]        snap_err_cnt;
    wire [15:0]        snap_unlock_cnt;
    wire [15:0]        snap_fifo_err_cnt;
    wire signed [16:0] snap_freq_q;
    wire signed [22:0] snap_debt_q;
    wire [31:0]        snap_rx_word;

    prbs32_chk_ber42 u_ber (
        .clk               (tc_rx_clk_div2),
        .core_rst_n        (core_rst_n),
        .in_valid          (tc_rx_valid),
        .in_word           (tc_rx_data32),
        .chk_pat_sel       (csr_rx_chk_pat_sel),
        .user_word         (csr_tx_user_word),
        .ber_en_async      (csr_ber_en),
        .ber_clr_tog_async (csr_ber_clr_tog),
        .ber_snap_tog_async(csr_ber_snap_tog),
        .host_error_async  (core_host_error),
        .tx_underrun_async (core_tx_underrun),
        .pll_locked_async  (core_pll_locked),
        .rx_cdr_locked     (core_rx_cdr_locked),
        .ber_locked        (ber_locked),
        .ber_err_pulse     (ber_err_pulse),
        .ber_snap_ack      (ber_snap_ack),
        .snap_valid        (snap_valid),
        .snap_en_word_o    (snap_en_word),
        .snap_en_err_o     (snap_en_err),
        .snap_en_evt_o     (snap_en_evt),
        .snap_en_cdr_o     (snap_en_cdr),
        .snap_en_rxw_o     (snap_en_rxw),
        .live_word_cnt     (live_word_cnt),
        .live_err_cnt      (live_err_cnt),
        .live_unlock_cnt   (live_unlock_cnt),
        .live_fifo_err_cnt (live_fifo_err_cnt),
        .live_rx_word      (live_rx_word)
    );

    ber_snap_bank u_snap_bank (
        .clk            (tc_rx_clk_div2),
        .snap_en_word   (snap_en_word),
        .snap_en_err    (snap_en_err),
        .snap_en_evt    (snap_en_evt),
        .snap_en_cdr    (snap_en_cdr),
        .snap_en_rxw    (snap_en_rxw),
        .in_word_cnt    (live_word_cnt),
        .in_err_cnt     (live_err_cnt),
        .in_unlock_cnt  (live_unlock_cnt),
        .in_fifo_err_cnt(live_fifo_err_cnt),
        .in_freq_q      (core_rx_cdr_frequency_q),
        .in_debt_q      (core_rx_cdr_phase_debt_q),
        .in_rx_word     (live_rx_word),
        .snap_word_q    (snap_word_q),
        .snap_err_q     (snap_err_cnt),
        .snap_unlock_q  (snap_unlock_cnt),
        .snap_fifo_err_q(snap_fifo_err_cnt),
        .snap_freq_r    (snap_freq_q),
        .snap_debt_r    (snap_debt_q),
        .snap_rx_word_r (snap_rx_word)
    );

    assign rx_align_out = core_rx_aligned | ber_locked;

    // =========================================================================
    // 9. PLL-Independent 4-Wire SPI Mode-0 Slave + 32-bit CSR Bank
    // =========================================================================
    spi_csr_slave u_spi (
        .rst_n                  (rst_n),
        .spi_cs_n               (spi_cs_n),
        .spi_sclk               (spi_sclk),
        .spi_mosi               (spi_mosi),
        .spi_miso               (spi_miso),
        .test_mode              (test_mode),
        .csr_soft_rst_n         (csr_soft_rst_n),
        .csr_arst_n_csr         (csr_arst_n_csr),
        .csr_dig_loopback_en    (csr_dig_loopback_en),
        .csr_ldo_en             (ldo_en),
        .csr_ana_rst_n_ovr      (csr_ana_rst_n_ovr),
        .csr_clk_obs_sel        (csr_clk_obs_sel),
        .csr_atest_sel          (atest_sel),
        .csr_atest_en           (atest_en),
        .csr_pll_enable         (csr_pll_enable),
        .csr_pll_start          (csr_pll_start),
        .csr_pll_abort          (csr_pll_abort),
        .csr_pll_tclass         (csr_pll_tclass),
        .csr_pll_lo_run         (csr_pll_lo_run),
        .csr_pll_hi_run         (csr_pll_hi_run),
        .csr_pll_stop_sel       (csr_pll_stop_sel),
        .csr_pll_stop_code      (csr_pll_stop_code),
        .csr_vco_code_ovr_en    (csr_vco_code_ovr_en),
        .csr_rz_sel             (rz_sel),
        .csr_icp_sel            (icp_sel),
        .csr_dly_sel            (dly_sel),
        .csr_sspd_mode_en       (sspd_mode_en),
        .csr_vco_code_ovr       (csr_vco_code_ovr),
        .csr_cp_en_ovr_en       (csr_cp_en_ovr_en),
        .csr_cp_en_ovr_val      (csr_cp_en_ovr_val),
        .csr_tx_enable          (csr_tx_enable),
        .csr_tx_pat_sel         (csr_tx_pat_sel),
        .csr_tx_sw              (tx_sw),
        .csr_tx_ei              (tx_ei),
        .csr_tx_ffe_en          (tx_ffe_en),
        .csr_tx_m               (tx_m),
        .csr_tx_f               (tx_f),
        .csr_tx_err_inj_tog     (csr_tx_err_inj_tog),
        .csr_tx_user_word       (csr_tx_user_word),
        .csr_rx_cdr_enable      (csr_rx_cdr_enable),
        .csr_rx_training_enable (csr_rx_training_enable),
        .csr_rx_eq              (rx_eq),
        .csr_rx_chk_pat_sel     (csr_rx_chk_pat_sel),
        .csr_pi_ovr_en          (csr_pi_ovr_en),
        .csr_pi_ovr_code        (csr_pi_ovr_code),
        .csr_ber_clr_tog        (csr_ber_clr_tog),
        .csr_ber_snap_tog       (csr_ber_snap_tog),
        .csr_ber_en             (csr_ber_en),
        .st_pll_locked          (core_pll_locked),
        .st_pll_busy            (core_pll_busy),
        .st_pll_fault           (core_pll_fault),
        .st_pll_state_id        (core_pll_state_id),
        .st_pll_fault_code      (core_pll_fault_code),
        .st_vco_code            (vco_code),
        .st_pll_coarse_busy     (core_pll_coarse_busy),
        .st_pll_coarse_done     (core_pll_coarse_done),
        .st_pll_fast_end        (core_pll_fast_end),
        .st_pll_slow_end        (core_pll_slow_end),
        .st_sspd_active_async   (sspd_active),
        .st_sspd_vctrl_ok       (sspd_vctrl_ok_q),
        .st_pll_lo_code         (pll_lo_code),
        .st_pll_hi_code         (pll_hi_code),
        .st_rx_cdr_locked       (core_rx_cdr_locked),
        .st_rx_cdr_holdover     (core_rx_cdr_holdover),
        .st_rx_cdr_range_limited(core_rx_cdr_range_limited),
        .st_rx_aligned          (core_rx_aligned),
        .st_rx_word_online      (core_rx_word_online),
        .st_host_online         (core_host_online),
        .st_host_error          (core_host_error),
        .st_tx_underrun         (core_tx_underrun),
        .st_rx_offset           (core_rx_offset),
        .st_rx_phase_code       (rx_phase_code),
        .st_ber_locked          (ber_locked),
        .st_ber_snap_ack_async  (ber_snap_ack),
        .snap_valid             (snap_valid),
        .snap_bit_cnt           (snap_bit_cnt),
        .snap_err_cnt           (snap_err_cnt),
        .snap_unlock_cnt        (snap_unlock_cnt),
        .snap_fifo_err_cnt      (snap_fifo_err_cnt),
        .snap_freq_q            (snap_freq_q),
        .snap_debt_q            (snap_debt_q),
        .snap_rx_word           (snap_rx_word)
    );
endmodule
