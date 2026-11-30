// PLL-Independent 4-Wire SPI Mode-0 Slave + 32-bit CSR Bank (serdes_digital_top_v4_testchip).
//
// Protocol (SPI Mode 0: CPOL=0, CPHA=0; MSB-first; 40 SCLK cycles per transaction):
//   - Bits [39:32] (rising edges 0..7): {rw (1=Write, 0=Read), addr[6:0] (0x00..0x3F)}
//   - Bits [31:0]  (cycles 8..39):      32-bit data MSB-first
//       * Read : loaded on falling edge 7, shifted out on falling edges 8..38 (sampled by master on rising edges 8..39)
//       * Write: shifted in on rising edges 8..39, committed atomically on rising edge 39
//   - Runs strictly on spi_sclk (<= 20 MHz) + hardware async rst_n (100% functional with PLL OFF/UNLOCKED!).
//   - Strict D-C1 sync1 fanout=1 on async status synchronizers (spi_snap_ack_s0 -> s1, spi_sspd_act_s0 -> s1).
module spi_csr_slave (
    input  wire               rst_n,
    // 4-Wire SPI Mode-0 interface
    input  wire               spi_cs_n,
    input  wire               spi_sclk,
    input  wire               spi_mosi,
    output wire               spi_miso,
    // Hardware autonomous bringup strap
    input  wire               test_mode,

    // 0x01 GLOBAL_CTRL (RW)
    output reg                csr_soft_rst_n,
    output reg                csr_arst_n_csr,
    output reg                csr_dig_loopback_en,
    output reg                csr_ldo_en,
    output reg                csr_ana_rst_n_ovr,
    output reg  [2:0]         csr_clk_obs_sel,
    output reg  [2:0]         csr_atest_sel,
    output reg                csr_atest_en,

    // 0x02 PLL_CTRL (RW)
    output wire               csr_pll_enable,
    output wire               csr_pll_start,
    output reg                csr_pll_abort,
    output reg  [1:0]         csr_pll_tclass,
    output reg  [3:0]         csr_pll_lo_run,
    output reg  [3:0]         csr_pll_hi_run,
    output reg  [2:0]         csr_pll_stop_sel,
    output reg  [11:0]        csr_pll_stop_code,
    output reg                csr_vco_code_ovr_en,

    // 0x03 PLL_ANALOG_CFG (RW)
    output reg  [1:0]         csr_rz_sel,
    output reg  [1:0]         csr_icp_sel,
    output reg  [1:0]         csr_dly_sel,
    output reg                csr_sspd_mode_en,
    output reg  [4:0]         csr_vco_code_ovr,
    output reg                csr_cp_en_ovr_en,
    output reg                csr_cp_en_ovr_val,

    // 0x04 TX_CTRL (RW)
    output wire               csr_tx_enable,
    output wire [2:0]         csr_tx_pat_sel,
    output reg  [1:0]         csr_tx_sw,
    output reg                csr_tx_ei,
    output reg                csr_tx_ffe_en,
    output reg  [4:0]         csr_tx_m,
    output reg  [2:0]         csr_tx_f,
    output reg                csr_tx_err_inj_tog,

    // 0x05 TX_USER_WORD (RW)
    output reg  [31:0]        csr_tx_user_word,

    // 0x06 RX_CTRL (RW)
    output wire               csr_rx_cdr_enable,
    output wire               csr_rx_training_enable,
    output reg  [1:0]         csr_rx_eq,
    output wire [2:0]         csr_rx_chk_pat_sel,
    output reg                csr_pi_ovr_en,
    output reg  [5:0]         csr_pi_ovr_code,

    // 0x07 BER_CTRL (RW)
    output reg                csr_ber_clr_tog,
    output reg                csr_ber_snap_tog,
    output reg                csr_ber_en,

    // 0x08 PLL_STATUS (RO inputs)
    input  wire               st_pll_locked,
    input  wire               st_pll_busy,
    input  wire               st_pll_fault,
    input  wire [2:0]         st_pll_state_id,
    input  wire [2:0]         st_pll_fault_code,
    input  wire [4:0]         st_vco_code,
    input  wire               st_pll_coarse_busy,
    input  wire               st_pll_coarse_done,
    input  wire               st_pll_fast_end,
    input  wire               st_pll_slow_end,
    input  wire               st_sspd_active_async,
    input  wire               st_sspd_vctrl_ok,
    input  wire [3:0]         st_pll_lo_code,
    input  wire [3:0]         st_pll_hi_code,

    // 0x09 RX_STATUS (RO inputs)
    input  wire               st_rx_cdr_locked,
    input  wire               st_rx_cdr_holdover,
    input  wire               st_rx_cdr_range_limited,
    input  wire               st_rx_aligned,
    input  wire               st_rx_word_online,
    input  wire               st_host_online,
    input  wire               st_host_error,
    input  wire               st_tx_underrun,
    input  wire [3:0]         st_rx_offset,
    input  wire [5:0]         st_rx_phase_code,
    input  wire               st_ber_locked,
    input  wire               st_ber_snap_ack_async,

    // 0x0A..0x10 Atomic BER & CDR Snapshot inputs (frozen in rx_clk_div2)
    input  wire               snap_valid,
    input  wire [41:0]        snap_bit_cnt,
    input  wire [31:0]        snap_err_cnt,
    input  wire [15:0]        snap_unlock_cnt,
    input  wire [15:0]        snap_fifo_err_cnt,
    input  wire signed [16:0] snap_freq_q,
    input  wire signed [22:0] snap_debt_q,
    input  wire [31:0]        snap_rx_word
);
    localparam [31:0] CHIP_ID_VAL = 32'h5345_5235; // "SER5"

    // Internal raw CSR bits affected by test_mode autonomous boot strap
    reg       pll_enable_r;
    reg       pll_start_r;
    reg       tx_enable_r;
    reg [2:0] tx_pat_sel_r;
    reg       tx_pat_written_r;
    reg       rx_cdr_enable_r;
    reg       rx_training_enable_r;
    reg [2:0] rx_chk_pat_sel_r;

    assign csr_pll_enable         = pll_enable_r | test_mode;
    assign csr_pll_start          = pll_start_r  | test_mode;
    assign csr_tx_enable          = tx_enable_r  | test_mode;
    assign csr_tx_pat_sel         = (test_mode && !tx_pat_written_r) ? 3'd1 : tx_pat_sel_r;
    assign csr_rx_cdr_enable      = rx_cdr_enable_r      | test_mode;
    assign csr_rx_training_enable = rx_training_enable_r | test_mode;
    assign csr_rx_chk_pat_sel     = rx_chk_pat_sel_r; // resets to 3'd1 (PRBS7) in both modes

    // Strict D-C1 2-FF synchronizers into spi_sclk (settled during 8-bit command phase before MISO load!)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg spi_snap_ack_s0, spi_snap_ack_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg spi_sspd_act_s0, spi_sspd_act_s1;
    always @(posedge spi_sclk or negedge rst_n) begin
        if (!rst_n) begin
            spi_snap_ack_s0 <= 1'b0;
            spi_snap_ack_s1 <= 1'b0;
            spi_sspd_act_s0 <= 1'b0;
            spi_sspd_act_s1 <= 1'b0;
        end else begin
            spi_snap_ack_s0 <= st_ber_snap_ack_async;
            spi_snap_ack_s1 <= spi_snap_ack_s0;
            spi_sspd_act_s0 <= st_sspd_active_async;
            spi_sspd_act_s1 <= spi_sspd_act_s0;
        end
    end

    // SPI Frame State (async reset when rst_n==0 or spi_cs_n==1)
    wire spi_frame_rst_n = rst_n & ~spi_cs_n;

    reg [5:0]  bit_cnt;
    reg        cmd_rw;
    reg [6:0]  addr_reg;
    reg [30:0] rx_shift;
    reg [31:0] tx_shift;

    // Combinational CSR Read Mux (evaluated cleanly on falling edge 7 with 25 ns half-cycle budget!)
    reg [31:0] rdata_mux;
    always @* begin
        case (addr_reg)
            7'h00: rdata_mux = CHIP_ID_VAL;
            7'h01: rdata_mux = {
                20'd0,
                csr_atest_en,
                csr_atest_sel,
                csr_clk_obs_sel,
                csr_ana_rst_n_ovr,
                csr_ldo_en,
                csr_dig_loopback_en,
                csr_arst_n_csr,
                csr_soft_rst_n
            };
            7'h02: rdata_mux = {
                3'd0,
                csr_vco_code_ovr_en,
                csr_pll_stop_code,
                csr_pll_stop_sel,
                csr_pll_hi_run,
                csr_pll_lo_run,
                csr_pll_tclass,
                csr_pll_abort,
                csr_pll_start,
                csr_pll_enable
            };
            7'h03: rdata_mux = {
                18'd0,
                csr_cp_en_ovr_val,
                csr_cp_en_ovr_en,
                csr_vco_code_ovr,
                csr_sspd_mode_en,
                csr_dly_sel,
                csr_icp_sel,
                csr_rz_sel
            };
            7'h04: rdata_mux = {
                15'd0,
                1'b0, // tx_err_inj_pulse is self-clearing W1P
                csr_tx_f,
                csr_tx_m,
                csr_tx_ffe_en,
                csr_tx_ei,
                csr_tx_sw,
                csr_tx_pat_sel,
                csr_tx_enable
            };
            7'h05: rdata_mux = csr_tx_user_word;
            7'h06: rdata_mux = {
                18'd0,
                csr_pi_ovr_code,
                csr_pi_ovr_en,
                csr_rx_chk_pat_sel,
                csr_rx_eq,
                csr_rx_training_enable,
                csr_rx_cdr_enable
            };
            7'h07: rdata_mux = {
                29'd0,
                csr_ber_en,
                csr_ber_snap_tog,
                csr_ber_clr_tog
            };
            7'h08: rdata_mux = {
                4'd0,
                st_pll_hi_code,
                st_pll_lo_code,
                st_sspd_vctrl_ok,
                spi_sspd_act_s1,
                st_pll_slow_end,
                st_pll_fast_end,
                st_pll_coarse_done,
                st_pll_coarse_busy,
                st_vco_code,
                st_pll_fault_code,
                st_pll_state_id,
                st_pll_fault,
                st_pll_busy,
                st_pll_locked
            };
            7'h09: rdata_mux = {
                12'd0,
                spi_snap_ack_s1,
                st_ber_locked,
                st_rx_phase_code,
                st_rx_offset,
                st_tx_underrun,
                st_host_error,
                st_host_online,
                st_rx_word_online,
                st_rx_aligned,
                st_rx_cdr_range_limited,
                st_rx_cdr_holdover,
                st_rx_cdr_locked
            };
            7'h0A: rdata_mux = snap_valid ? snap_bit_cnt[31:0]                      : 32'd0;
            7'h0B: rdata_mux = snap_valid ? {22'd0, snap_bit_cnt[41:32]}            : 32'd0;
            7'h0C: rdata_mux = snap_valid ? snap_err_cnt                            : 32'd0;
            7'h0D: rdata_mux = snap_valid ? {snap_fifo_err_cnt, snap_unlock_cnt}    : 32'd0;
            7'h0E: rdata_mux = snap_valid ? {{15{snap_freq_q[16]}}, snap_freq_q}    : 32'd0;
            7'h0F: rdata_mux = snap_valid ? {{9{snap_debt_q[22]}}, snap_debt_q}     : 32'd0;
            7'h10: rdata_mux = snap_valid ? snap_rx_word                            : 32'd0;
            default: rdata_mux = 32'd0;
        endcase
    end

    // Rising edge: sample MOSI command/addr/data
    always @(posedge spi_sclk or negedge spi_frame_rst_n) begin
        if (!spi_frame_rst_n) begin
            bit_cnt  <= 6'd0;
            cmd_rw   <= 1'b0;
            addr_reg <= 7'd0;
        end else begin
            if (bit_cnt == 6'd0) begin
                cmd_rw  <= spi_mosi;
                bit_cnt <= 6'd1;
            end else if (bit_cnt < 6'd8) begin
                addr_reg <= {addr_reg[5:0], spi_mosi};
                bit_cnt  <= bit_cnt + 6'd1;
            end else if (bit_cnt < 6'd40) begin
                bit_cnt  <= bit_cnt + 6'd1;
            end
        end
    end

    // Non-reset MOSI shift data register (maps to compact dfxtp!)
    always @(posedge spi_sclk) begin
        if (!spi_cs_n && (bit_cnt >= 6'd8) && (bit_cnt < 6'd39)) begin
            rx_shift <= {rx_shift[29:0], spi_mosi};
        end
    end

    // Falling edge: load read word after 8th rising edge, shift MSB-first on MISO
    always @(negedge spi_sclk or negedge spi_frame_rst_n) begin
        if (!spi_frame_rst_n) begin
            tx_shift <= 32'd0;
        end else if (bit_cnt == 6'd8) begin
            tx_shift <= (!cmd_rw) ? rdata_mux : 32'd0;
        end else if (bit_cnt > 6'd8) begin
            tx_shift <= {tx_shift[30:0], 1'b0};
        end
    end
    assign spi_miso = tx_shift[31];

    // Atomic 32-bit CSR write commit on rising edge 39 (resets ONLY on hardware rst_n!)
    wire [31:0] wdata_full = {rx_shift[30:0], spi_mosi};
    wire        wr_commit  = (!spi_cs_n) && cmd_rw && (bit_cnt == 6'd39);

    always @(posedge spi_sclk or negedge rst_n) begin
        if (!rst_n) begin
            // 0x01 GLOBAL_CTRL defaults
            csr_soft_rst_n       <= 1'b1;
            csr_arst_n_csr       <= 1'b1;
            csr_dig_loopback_en  <= 1'b0;
            csr_ldo_en           <= 1'b1;
            csr_ana_rst_n_ovr    <= 1'b1;
            csr_clk_obs_sel      <= 3'd0;
            csr_atest_sel        <= 3'd0;
            csr_atest_en         <= 1'b0;
            // 0x02 PLL_CTRL defaults
            pll_enable_r         <= 1'b0;
            pll_start_r          <= 1'b0;
            csr_pll_abort        <= 1'b0;
            csr_pll_tclass       <= 2'd1;
            csr_pll_lo_run       <= 4'd4;
            csr_pll_hi_run       <= 4'd4;
            csr_pll_stop_sel     <= 3'd0;
            csr_pll_stop_code    <= 12'd0;
            csr_vco_code_ovr_en  <= 1'b0;
            // 0x03 PLL_ANALOG_CFG defaults (safe Type-II default: sspd_mode_en=0!)
            csr_rz_sel           <= 2'b01;
            csr_icp_sel          <= 2'b01;
            csr_dly_sel          <= 2'b01;
            csr_sspd_mode_en     <= 1'b0;
            csr_vco_code_ovr     <= 5'd16;
            csr_cp_en_ovr_en     <= 1'b0;
            csr_cp_en_ovr_val    <= 1'b0;
            // 0x04 TX_CTRL defaults (full 1.0 Vppd swing, m=19, f=0, ffe=0)
            tx_enable_r          <= 1'b0;
            tx_pat_sel_r         <= 3'd0;
            tx_pat_written_r     <= 1'b0;
            csr_tx_sw            <= 2'b11;
            csr_tx_ei            <= 1'b0;
            csr_tx_ffe_en        <= 1'b0;
            csr_tx_m             <= 5'd19;
            csr_tx_f             <= 3'd0;
            csr_tx_err_inj_tog   <= 1'b0;
            // 0x05 TX_USER_WORD default
            csr_tx_user_word     <= 32'hB5E3_B5E3;
            // 0x06 RX_CTRL defaults
            rx_cdr_enable_r      <= 1'b0;
            rx_training_enable_r <= 1'b0;
            csr_rx_eq            <= 2'b01;
            rx_chk_pat_sel_r     <= 3'd1;
            csr_pi_ovr_en        <= 1'b0;
            csr_pi_ovr_code      <= 6'd0;
            // 0x07 BER_CTRL defaults
            csr_ber_clr_tog      <= 1'b0;
            csr_ber_snap_tog     <= 1'b0;
            csr_ber_en           <= 1'b1;
        end else if (wr_commit) begin
            case (addr_reg)
                7'h01: begin
                    csr_soft_rst_n      <= wdata_full[0];
                    csr_arst_n_csr      <= wdata_full[1];
                    csr_dig_loopback_en <= wdata_full[2];
                    csr_ldo_en          <= wdata_full[3];
                    csr_ana_rst_n_ovr   <= wdata_full[4];
                    csr_clk_obs_sel     <= wdata_full[7:5];
                    csr_atest_sel       <= wdata_full[10:8];
                    csr_atest_en        <= wdata_full[11];
                end
                7'h02: begin
                    pll_enable_r        <= wdata_full[0];
                    pll_start_r         <= wdata_full[1];
                    csr_pll_abort       <= wdata_full[2];
                    csr_pll_tclass      <= wdata_full[4:3];
                    csr_pll_lo_run      <= wdata_full[8:5];
                    csr_pll_hi_run      <= wdata_full[12:9];
                    csr_pll_stop_sel    <= wdata_full[15:13];
                    csr_pll_stop_code   <= wdata_full[27:16];
                    csr_vco_code_ovr_en <= wdata_full[28];
                end
                7'h03: begin
                    csr_rz_sel          <= wdata_full[1:0];
                    csr_icp_sel         <= wdata_full[3:2];
                    csr_dly_sel         <= wdata_full[5:4];
                    csr_sspd_mode_en    <= wdata_full[6];
                    csr_vco_code_ovr    <= wdata_full[11:7];
                    csr_cp_en_ovr_en    <= wdata_full[12];
                    csr_cp_en_ovr_val   <= wdata_full[13];
                end
                7'h04: begin
                    tx_enable_r         <= wdata_full[0];
                    tx_pat_sel_r        <= wdata_full[3:1];
                    tx_pat_written_r    <= 1'b1;
                    csr_tx_sw           <= wdata_full[5:4];
                    csr_tx_ei           <= wdata_full[6];
                    csr_tx_ffe_en       <= wdata_full[7];
                    csr_tx_m            <= wdata_full[12:8];
                    csr_tx_f            <= wdata_full[15:13];
                    if (wdata_full[16]) begin
                        csr_tx_err_inj_tog <= ~csr_tx_err_inj_tog;
                    end
                end
                7'h05: begin
                    csr_tx_user_word    <= wdata_full;
                end
                7'h06: begin
                    rx_cdr_enable_r      <= wdata_full[0];
                    rx_training_enable_r <= wdata_full[1];
                    csr_rx_eq            <= wdata_full[3:2];
                    rx_chk_pat_sel_r     <= wdata_full[6:4];
                    csr_pi_ovr_en        <= wdata_full[7];
                    csr_pi_ovr_code      <= wdata_full[13:8];
                end
                7'h07: begin
                    csr_ber_clr_tog     <= wdata_full[0];
                    csr_ber_snap_tog    <= wdata_full[1];
                    csr_ber_en          <= wdata_full[2];
                end
                default: begin
                    // Read-only or unmapped addresses ignore writes
                end
            endcase
        end
    end
endmodule
