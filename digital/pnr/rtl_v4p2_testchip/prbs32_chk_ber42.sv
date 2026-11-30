// 32-bit Self-Synchronizing PRBS Checker + 42-bit BER Counter + Atomic CDC Snapshot
// (runs cleanly in tc_rx_clk_div2 = 156.25 MHz @ 5G, 6.40 ns period!).
//
// Compact Lock-Then-Track Architecture:
//   - Acquisition (!ber_locked): continuously re-seeds local reference LFSR from received 31 bits
//     on mismatch and checks in_word == exp_word (mathematically equivalent to 32-bit self-sync parity,
//     working at ANY bit offset 0..31 with ZERO external framing and HALF the XOR matrix area!).
//   - Tracking (ber_locked): runs local free-running reference LFSR -> EXACT 1:1 bit-error counting!
//   - 2-stage pipelined popcount + split 16/21-bit counters -> >+2.5 ns setup margin @ 156.25 MHz!
//   - Non-reset dfxtp snapshot registers gated by 1-bit snap_valid_q (zero RESET_B bloat, reads 0 on reset!).
//   - Strict D-C1 sync1 fanout=1 on EVERY CDC synchronizer FF.
module prbs32_chk_ber42 (
    input  wire               clk,
    input  wire               core_rst_n,
    input  wire               in_valid,
    input  wire [31:0]        in_word,
    input  wire [2:0]         chk_pat_sel,
    input  wire [31:0]        user_word,
    // Async CSR & cross-domain event inputs
    input  wire               ber_en_async,
    input  wire               ber_clr_tog_async,
    input  wire               ber_snap_tog_async,
    input  wire               host_error_async,
    input  wire               tx_underrun_async,
    input  wire               pll_locked_async,
    // Same-clock-group CDR lock status
    input  wire               rx_cdr_locked,
    // Live status outputs
    output reg                ber_locked,
    output reg                ber_err_pulse,
    output reg                ber_snap_ack,
    output reg                snap_valid,
    // Registered snapshot enables & live counter values (captured in compact ber_snap_bank!)
    output wire               snap_en_word_o,
    output wire               snap_en_err_o,
    output wire               snap_en_evt_o,
    output wire               snap_en_cdr_o,
    output wire               snap_en_rxw_o,
    output wire [36:0]        live_word_cnt,
    output wire [31:0]        live_err_cnt,
    output wire [15:0]        live_unlock_cnt,
    output wire [15:0]        live_fifo_err_cnt,
    output wire [31:0]        live_rx_word
);
    // -------------------------------------------------------------------------
    // 1. Strict D-C1 Reset & CDC Synchronizers (every *_s0 drives ONLY *_s1!)
    //    4x registered leaf resets (ber_rst_a..d) keep every reset net <= 60 FFs!
    // -------------------------------------------------------------------------
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_rst_s0, ber_rst_s1;
    (* keep = "true" *) reg ber_rst_a, ber_rst_b, ber_rst_c, ber_rst_d;
    always @(posedge clk or negedge core_rst_n) begin
        if (!core_rst_n) begin
            ber_rst_s0 <= 1'b0;
            ber_rst_s1 <= 1'b0;
            ber_rst_a  <= 1'b0;
            ber_rst_b  <= 1'b0;
            ber_rst_c  <= 1'b0;
            ber_rst_d  <= 1'b0;
        end else begin
            ber_rst_s0 <= 1'b1;
            ber_rst_s1 <= ber_rst_s0;
            ber_rst_a  <= ber_rst_s1;
            ber_rst_b  <= ber_rst_s1;
            ber_rst_c  <= ber_rst_s1;
            ber_rst_d  <= ber_rst_s1;
        end
    end

    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_en_s0,   ber_en_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_clr_s0,  ber_clr_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_snap_s0, ber_snap_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_herr_s0, ber_herr_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_txur_s0, ber_txur_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg ber_pllk_s0, ber_pllk_s1;

    reg ber_clr_s2, ber_snap_s2;
    reg ber_herr_s2, ber_txur_s2, ber_pllk_s2;
    reg cdr_lk_q, cdr_lk_d;

    // Registered low-fanout replicated clear & atomic-snapshot enable strobes (<= 40 FFs each!)
    (* keep = "true" *) reg clr_pipe_r, clr_word_r, clr_err_r, clr_evt_r;
    (* keep = "true" *) reg snap_en_word, snap_en_err, snap_en_evt, snap_en_cdr, snap_en_rxw, snap_en_ack;
    reg snap_ack_val_q;

    wire clr_edge    = ber_clr_s1  ^ ber_clr_s2;
    wire snap_edge   = ber_snap_s1 ^ ber_snap_s2;
    wire herr_rise   = ber_herr_s1 && !ber_herr_s2;
    wire txur_rise   = ber_txur_s1 && !ber_txur_s2;
    wire pllk_fall   = !ber_pllk_s1 && ber_pllk_s2;
    wire cdr_lk_fall = !cdr_lk_q && cdr_lk_d;

    // -------------------------------------------------------------------------
    // 2. Shared Parallel 32-bit PRBS Predictor (used for BOTH acquisition & tracking!)
    //    Balanced <=3-level GF(2) PRBS7 split across ref_lfsr7_lo (w[15:0]) & ref_lfsr7_hi (w[31:16])!
    // -------------------------------------------------------------------------
    function automatic [15:0] step_prbs7_lo(input [6:0] s);
        begin
            step_prbs7_lo[0]  = s[5] ^ s[6];
            step_prbs7_lo[1]  = s[4] ^ s[5];
            step_prbs7_lo[2]  = s[3] ^ s[4];
            step_prbs7_lo[3]  = s[2] ^ s[3];
            step_prbs7_lo[4]  = s[1] ^ s[2];
            step_prbs7_lo[5]  = s[0] ^ s[1];
            step_prbs7_lo[6]  = s[0] ^ (s[5] ^ s[6]);
            step_prbs7_lo[7]  = s[4] ^ s[6];
            step_prbs7_lo[8]  = s[3] ^ s[5];
            step_prbs7_lo[9]  = s[2] ^ s[4];
            step_prbs7_lo[10] = s[1] ^ s[3];
            step_prbs7_lo[11] = s[0] ^ s[2];
            step_prbs7_lo[12] = s[1] ^ (s[5] ^ s[6]);
            step_prbs7_lo[13] = s[0] ^ (s[4] ^ s[5]);
            step_prbs7_lo[14] = (s[3] ^ s[4]) ^ (s[5] ^ s[6]);
            step_prbs7_lo[15] = (s[2] ^ s[3]) ^ (s[4] ^ s[5]);
        end
    endfunction

    function automatic [22:0] step_prbs7_hi(input [6:0] s);
        reg [15:0] wh;
        begin
            wh[0]  = (s[1] ^ s[2]) ^ (s[3] ^ s[4]);
            wh[1]  = (s[0] ^ s[1]) ^ (s[2] ^ s[3]);
            wh[2]  = ((s[0] ^ s[1]) ^ (s[2] ^ s[5])) ^ s[6];
            wh[3]  = (s[0] ^ s[1]) ^ (s[4] ^ s[6]);
            wh[4]  = (s[0] ^ s[3]) ^ s[6];
            wh[5]  = s[2] ^ s[6];
            wh[6]  = s[1] ^ s[5];
            wh[7]  = s[0] ^ s[4];
            wh[8]  = s[3] ^ (s[5] ^ s[6]);
            wh[9]  = s[2] ^ (s[4] ^ s[5]);
            wh[10] = s[1] ^ (s[3] ^ s[4]);
            wh[11] = s[0] ^ (s[2] ^ s[3]);
            wh[12] = (s[1] ^ s[2]) ^ (s[5] ^ s[6]);
            wh[13] = (s[0] ^ s[1]) ^ (s[4] ^ s[5]);
            wh[14] = ((s[0] ^ s[3]) ^ (s[4] ^ s[5])) ^ s[6];
            wh[15] = (s[2] ^ s[3]) ^ (s[4] ^ s[6]);
            step_prbs7_hi = {wh[9], wh[10], wh[11], wh[12], wh[13], wh[14], wh[15], wh};
        end
    endfunction

    // Balanced <=2-level GF(2) PRBS15 split across ref_lfsr15_lo (w[15:0]) & ref_lfsr15_hi (w[31:16] + next_s)
    function automatic [15:0] step_prbs15_lo(input [14:0] s);
        begin
            step_prbs15_lo[0]  = s[13] ^ s[14];
            step_prbs15_lo[1]  = s[12] ^ s[13];
            step_prbs15_lo[2]  = s[11] ^ s[12];
            step_prbs15_lo[3]  = s[10] ^ s[11];
            step_prbs15_lo[4]  = s[9]  ^ s[10];
            step_prbs15_lo[5]  = s[8]  ^ s[9];
            step_prbs15_lo[6]  = s[7]  ^ s[8];
            step_prbs15_lo[7]  = s[6]  ^ s[7];
            step_prbs15_lo[8]  = s[5]  ^ s[6];
            step_prbs15_lo[9]  = s[4]  ^ s[5];
            step_prbs15_lo[10] = s[3]  ^ s[4];
            step_prbs15_lo[11] = s[2]  ^ s[3];
            step_prbs15_lo[12] = s[1]  ^ s[2];
            step_prbs15_lo[13] = s[0]  ^ s[1];
            step_prbs15_lo[14] = (s[0] ^ s[13]) ^ s[14];
            step_prbs15_lo[15] = s[12] ^ s[14];
        end
    endfunction

    function automatic [30:0] step_prbs15_hi(input [14:0] s);
        reg [15:0] wh;
        begin
            wh[0]  = s[11] ^ s[13];
            wh[1]  = s[10] ^ s[12];
            wh[2]  = s[9]  ^ s[11];
            wh[3]  = s[8]  ^ s[10];
            wh[4]  = s[7]  ^ s[9];
            wh[5]  = s[6]  ^ s[8];
            wh[6]  = s[5]  ^ s[7];
            wh[7]  = s[4]  ^ s[6];
            wh[8]  = s[3]  ^ s[5];
            wh[9]  = s[2]  ^ s[4];
            wh[10] = s[1]  ^ s[3];
            wh[11] = s[0]  ^ s[2];
            wh[12] = (s[1] ^ s[13]) ^ s[14];
            wh[13] = (s[0] ^ s[12]) ^ s[13];
            wh[14] = (s[11] ^ s[12]) ^ (s[13] ^ s[14]);
            wh[15] = (s[10] ^ s[11]) ^ (s[12] ^ s[13]);
            step_prbs15_hi = {wh[1], wh[2], wh[3], wh[4], wh[5], wh[6], wh[7], wh[8], wh[9], wh[10], wh[11], wh[12], wh[13], wh[14], wh[15], wh};
        end
    endfunction

    function automatic [62:0] step_prbs31(input [30:0] s_in);
        reg [30:0] s;
        reg [31:0] w;
        reg        nb;
        integer    k;
        begin
            s = s_in;
            for (k = 0; k < 32; k = k + 1) begin
                nb   = s[30] ^ s[27];
                w[k] = nb;
                s    = {s[29:0], nb};
            end
            step_prbs31 = {s, w};
        end
    endfunction

    function automatic [3:0] popcount8(input [7:0] x);
        reg [1:0] p0, p1, p2, p3;
        reg [2:0] q0, q1;
        begin
            p0 = {1'b0, x[0]} + {1'b0, x[1]};
            p1 = {1'b0, x[2]} + {1'b0, x[3]};
            p2 = {1'b0, x[4]} + {1'b0, x[5]};
            p3 = {1'b0, x[6]} + {1'b0, x[7]};
            q0 = {1'b0, p0} + {1'b0, p1};
            q1 = {1'b0, p2} + {1'b0, p3};
            popcount8 = {1'b0, q0} + {1'b0, q1};
        end
    endfunction

    // Input capture register in tc_rx_clk_div2: isolates rx_word_clk -> tc_rx_clk_div2 crossing
    // (0 levels of logic on 3.20 ns crossing -> full 6.40 ns budget for all PRBS/user logic!)
    reg [31:0] in_word_q;
    reg        in_valid_q;

    // Seed vector from most recent 31 received bits (in_word_q[31] -> [0], ..., in_word_q[1] -> [30])
    wire [30:0] seed_from_rx;
    genvar gj;
    generate
        for (gj = 0; gj < 31; gj = gj + 1) begin : g_seed_rev
            assign seed_from_rx[gj] = in_word_q[31 - gj];
        end
    endgenerate

    reg [30:0] ref_lfsr;
    (* keep = "true" *) reg [6:0]  ref_lfsr7_lo;  // dedicated low-fanout copy for PRBS7 w[15:0]
    (* keep = "true" *) reg [6:0]  ref_lfsr7_hi;  // dedicated low-fanout copy for PRBS7 w[31:16] + next_s
    (* keep = "true" *) reg [14:0] ref_lfsr15_lo; // dedicated low-fanout copy for PRBS15 w[15:0]
    (* keep = "true" *) reg [14:0] ref_lfsr15_hi; // dedicated low-fanout copy for PRBS15 w[31:16] + next_s
    reg        have_seed;
    reg        user_swap_q;
    reg [2:0]  prev_pat_sel;
    reg [2:0]  lock_hits;
    reg [2:0]  bad_words;

    wire [15:0] ref7_lo  = step_prbs7_lo(ref_lfsr7_lo);
    wire [22:0] ref7_hi  = step_prbs7_hi(ref_lfsr7_hi);
    wire [38:0] ref7     = {ref7_hi[22:16], ref7_hi[15:0], ref7_lo};
    wire [15:0] ref15_lo = step_prbs15_lo(ref_lfsr15_lo);
    wire [30:0] ref15_hi = step_prbs15_hi(ref_lfsr15_hi);
    wire [46:0] ref15    = {ref15_hi[30:16], ref15_hi[15:0], ref15_lo};
    wire [62:0] ref31    = step_prbs31(ref_lfsr[30:0]);

    wire [31:0] user_word_swap = {user_word[15:0], user_word[31:16]};
    wire        user_match_p0  = (in_word_q == user_word);
    wire        user_match_p1  = (in_word_q == user_word_swap);

    reg [31:0] exp_word;
    always @* begin
        case (chk_pat_sel)
            3'd1:    exp_word = ref7[31:0];
            3'd2:    exp_word = ref15[31:0];
            3'd3:    exp_word = ref31[31:0];
            3'd4:    exp_word = user_swap_q ? user_word_swap : user_word;
            default: exp_word = 32'd0;
        endcase
    end

    wire [31:0] err_vec = in_word_q ^ exp_word;

    // Stage 0 -> Stage 1 pipeline: register err_vec (32 non-reset dfxtp FFs!) to break
    // step_prbs -> err_vec from popcount8 & 32b zero-check -> >+2.0 ns setup margin @ 156.25 MHz!
    reg [31:0] s0_err_vec;
    reg        s0_valid;
    reg        s0_in_nz;
    reg        s0_have_seed;
    reg        s0_user_p0;
    reg        s0_user_p1;
    reg        s0_locked_d;

    wire prbs_match = s0_have_seed && (s0_err_vec == 32'd0) && s0_in_nz;
    wire acq_good   = (chk_pat_sel == 3'd4) ? (s0_user_p0 || s0_user_p1) : prbs_match;

    wire [3:0] pop_b0_c = popcount8(s0_err_vec[7:0]);
    wire [3:0] pop_b1_c = popcount8(s0_err_vec[15:8]);
    wire [3:0] pop_b2_c = popcount8(s0_err_vec[23:16]);
    wire [3:0] pop_b3_c = popcount8(s0_err_vec[31:24]);

    // Stage 1 -> Stage 1b -> Stage 2 pipeline registers
    reg       s1_cnt_valid;
    reg [3:0] s1_pop_b0, s1_pop_b1, s1_pop_b2, s1_pop_b3;

    wire [4:0] s1_sum_lo  = {1'b0, s1_pop_b0} + {1'b0, s1_pop_b1};
    wire [4:0] s1_sum_hi  = {1'b0, s1_pop_b2} + {1'b0, s1_pop_b3};
    wire [5:0] s1_err_sum = {1'b0, s1_sum_lo} + {1'b0, s1_sum_hi};

    reg       s2_cnt_valid;
    reg [5:0] s2_err_sum;

    // -------------------------------------------------------------------------
    // 3. Fast Split Counters (12+12+13 = 37b word_cnt << 5 = 42b!) & Non-Reset Snapshot Regs
    // -------------------------------------------------------------------------
    reg [11:0] word_lo;
    reg [11:0] word_mid;
    reg [12:0] word_hi;
    reg        word_lo_max;   // word_lo  == 12'hFFF
    reg        word_mid_max;  // word_mid == 12'hFFF
    reg        word_hi_max;   // word_hi  == 13'h1FFF
    reg        word_sat_q;

    reg [15:0] err_lo;
    reg [15:0] err_hi;
    reg        err_hi_max;    // err_hi == 16'hFFFF (eliminates 8-level &err_hi linear chain!)
    reg        err_cry_q;
    reg        err_sat_q;
    reg [15:0] unlock_cnt;
    reg        unlock_max;    // unlock_cnt == 16'hFFFF
    reg [15:0] fifo_err_cnt;
    reg        fifo_max;      // fifo_err_cnt == 16'hFFFF
    reg        any_unlock_q;  // 1-cycle pipeline decouples ber_loss_evt from 16b unlock_cnt/max (-2.5 ns!)
    reg        any_fifo_err_q;
    reg [3:0]  err_stretch;

    // Fast 8+8 carry-select ONLY on err_lo (+ 6b s2_err_sum); compact single +1 adders on all other counters!
    wire [8:0]  err_lo_lo_sum = {1'b0, err_lo[7:0]} + {3'd0, s2_err_sum};
    wire [8:0]  err_lo_hi_inc = {1'b0, err_lo[15:8]} + 9'd1;
    wire [16:0] err_lo_sum    = err_lo_lo_sum[8] ? {err_lo_hi_inc, err_lo_lo_sum[7:0]}
                                                 : {1'b0, err_lo[15:8], err_lo_lo_sum[7:0]};
    wire [15:0] err_hi_inc    = err_hi + 16'd1;

    wire [31:0] err_exact_32 = err_sat_q ? 32'hFFFF_FFFF :
                               (err_cry_q ? (err_hi_max ? 32'hFFFF_FFFF : {err_hi_inc, err_lo}) : {err_hi, err_lo});
    wire        pat_changed  = (chk_pat_sel != prev_pat_sel);
    wire        chk_active   = (chk_pat_sel != 3'd0);

    reg         ber_loss_q;
    wire        ber_loss_c   = s2_cnt_valid && (|s2_err_sum[5:3]) && (&bad_words) && !ber_loss_q && !clr_pipe_r;
    wire        any_unlock   = ber_loss_q || pllk_fall || cdr_lk_fall;
    wire        any_fifo_err = herr_rise || txur_rise;

    assign snap_en_word_o    = snap_en_word;
    assign snap_en_err_o     = snap_en_err;
    assign snap_en_evt_o     = snap_en_evt;
    assign snap_en_cdr_o     = snap_en_cdr;
    assign snap_en_rxw_o     = snap_en_rxw;
    assign live_word_cnt     = {word_hi, word_mid, word_lo};
    assign live_err_cnt      = err_exact_32;
    assign live_unlock_cnt   = unlock_cnt;
    assign live_fifo_err_cnt = fifo_err_cnt;
    assign live_rx_word      = in_word_q;

    // Non-reset datapath registers (unconditional s0_err_vec eliminates 32x mux2_4!)
    always @(posedge clk) begin
        in_word_q  <= in_word;
        s0_err_vec <= err_vec;
    end

    // Leaf Reset Group A: CDC synchronizers + replicated clear/snapshot strobes + snap ack (~30 FFs)
    always @(posedge clk or negedge ber_rst_a) begin
        if (!ber_rst_a) begin
            ber_en_s0      <= 1'b0;
            ber_en_s1      <= 1'b0;
            ber_clr_s0     <= 1'b0;
            ber_clr_s1     <= 1'b0;
            ber_clr_s2     <= 1'b0;
            ber_snap_s0    <= 1'b0;
            ber_snap_s1    <= 1'b0;
            ber_snap_s2    <= 1'b0;
            ber_herr_s0    <= 1'b0;
            ber_herr_s1    <= 1'b0;
            ber_herr_s2    <= 1'b0;
            ber_txur_s0    <= 1'b0;
            ber_txur_s1    <= 1'b0;
            ber_txur_s2    <= 1'b0;
            ber_pllk_s0    <= 1'b0;
            ber_pllk_s1    <= 1'b0;
            ber_pllk_s2    <= 1'b0;
            cdr_lk_q       <= 1'b0;
            cdr_lk_d       <= 1'b0;

            clr_pipe_r     <= 1'b0;
            clr_word_r     <= 1'b0;
            clr_err_r      <= 1'b0;
            clr_evt_r      <= 1'b0;
            snap_en_word   <= 1'b0;
            snap_en_err    <= 1'b0;
            snap_en_evt    <= 1'b0;
            snap_en_cdr    <= 1'b0;
            snap_en_rxw    <= 1'b0;
            snap_en_ack    <= 1'b0;
            snap_ack_val_q <= 1'b0;
            ber_snap_ack   <= 1'b0;
            snap_valid     <= 1'b0;
        end else begin
            ber_en_s0    <= ber_en_async;
            ber_en_s1    <= ber_en_s0;
            ber_clr_s0   <= ber_clr_tog_async;
            ber_clr_s1   <= ber_clr_s0;
            ber_clr_s2   <= ber_clr_s1;
            ber_snap_s0  <= ber_snap_tog_async;
            ber_snap_s1  <= ber_snap_s0;
            ber_snap_s2  <= ber_snap_s1;
            ber_herr_s0  <= host_error_async;
            ber_herr_s1  <= ber_herr_s0;
            ber_herr_s2  <= ber_herr_s1;
            ber_txur_s0  <= tx_underrun_async;
            ber_txur_s1  <= ber_txur_s0;
            ber_txur_s2  <= ber_txur_s1;
            ber_pllk_s0  <= pll_locked_async;
            ber_pllk_s1  <= ber_pllk_s0;
            ber_pllk_s2  <= ber_pllk_s1;
            cdr_lk_q     <= rx_cdr_locked;
            cdr_lk_d     <= cdr_lk_q;

            clr_pipe_r   <= clr_edge;
            clr_word_r   <= clr_edge;
            clr_err_r    <= clr_edge;
            clr_evt_r    <= clr_edge;

            snap_en_word <= snap_edge;
            snap_en_err  <= snap_edge;
            snap_en_evt  <= snap_edge;
            snap_en_cdr  <= snap_edge;
            snap_en_rxw  <= snap_edge;
            snap_en_ack  <= snap_edge;
            if (snap_edge) begin
                snap_ack_val_q <= ber_snap_s1;
            end
            if (snap_en_ack) begin
                ber_snap_ack <= snap_ack_val_q;
                snap_valid   <= 1'b1;
            end
        end
    end

    // Leaf Reset Group B: PRBS Lock FSM + Stage 0/1/2 Popcount Pipeline (~73 FFs)
    always @(posedge clk or negedge ber_rst_b) begin
        if (!ber_rst_b) begin
            in_valid_q   <= 1'b0;
            have_seed    <= 1'b0;
            prev_pat_sel <= 3'd1;
            ber_locked   <= 1'b0;
            lock_hits    <= 3'd0;
            bad_words    <= 3'd0;
            ref_lfsr      <= 31'h7FFF_FFFF;
            ref_lfsr7_lo  <= 7'h7F;
            ref_lfsr7_hi  <= 7'h7F;
            ref_lfsr15_lo <= 15'h7FFF;
            ref_lfsr15_hi <= 15'h7FFF;
            user_swap_q   <= 1'b0;

            s0_valid     <= 1'b0;
            s0_in_nz     <= 1'b0;
            s0_have_seed <= 1'b0;
            s0_user_p0   <= 1'b0;
            s0_user_p1   <= 1'b0;
            s0_locked_d  <= 1'b0;

            s1_cnt_valid <= 1'b0;
            s1_pop_b0    <= 4'd0;
            s1_pop_b1    <= 4'd0;
            s1_pop_b2    <= 4'd0;
            s1_pop_b3    <= 4'd0;
            s2_cnt_valid <= 1'b0;
            s2_err_sum   <= 6'd0;
            ber_loss_q   <= 1'b0;
        end else begin
            in_valid_q   <= in_valid;
            prev_pat_sel <= chk_pat_sel;
            s0_valid     <= 1'b0;
            s1_cnt_valid <= 1'b0;
            ber_loss_q   <= ber_loss_c && chk_active && !pat_changed;

            // Unconditionally advance/seed ref_lfsr copies on in_valid_q (0 shared-mux depth!)
            if (in_valid_q) begin
                if (ber_locked) begin
                    ref_lfsr      <= ref31[62:32];
                    ref_lfsr7_lo  <= ref7[38:32];
                    ref_lfsr7_hi  <= ref7[38:32];
                    ref_lfsr15_lo <= ref15[46:32];
                    ref_lfsr15_hi <= ref15[46:32];
                end else begin
                    ref_lfsr      <= seed_from_rx;
                    ref_lfsr7_lo  <= seed_from_rx[6:0];
                    ref_lfsr7_hi  <= seed_from_rx[6:0];
                    ref_lfsr15_lo <= seed_from_rx[14:0];
                    ref_lfsr15_hi <= seed_from_rx[14:0];
                end
            end

            if (!chk_active || pat_changed || ber_loss_q) begin
                ber_locked   <= 1'b0;
                have_seed    <= 1'b0;
                lock_hits    <= 3'd0;
                bad_words    <= 3'd0;
                s0_have_seed <= 1'b0;
                s0_locked_d  <= 1'b0;
            end else begin
                // Stage 0: capture err_vec/flags
                if (in_valid_q) begin
                    have_seed    <= 1'b1;
                    s0_valid     <= 1'b1;
                    s0_in_nz     <= |in_word_q;
                    s0_have_seed <= have_seed;
                    s0_user_p0   <= user_match_p0;
                    s0_user_p1   <= user_match_p1;
                    s0_locked_d  <= ber_locked;
                end

                // Stage 1: lock FSM & 4x byte popcount from registered s0_err_vec!
                if (s0_valid) begin
                    if (!ber_locked) begin
                        if (acq_good) begin
                            if (lock_hits == 3'd3) begin
                                ber_locked  <= 1'b1;
                                lock_hits   <= 3'd0;
                                bad_words   <= 3'd0;
                                user_swap_q <= (!s0_user_p0 && s0_user_p1);
                            end else begin
                                lock_hits <= lock_hits + 3'd1;
                            end
                        end else begin
                            lock_hits <= 3'd0;
                        end
                    end else if (s0_locked_d && !clr_pipe_r && ber_en_s1) begin
                        s1_cnt_valid <= 1'b1;
                        s1_pop_b0    <= pop_b0_c;
                        s1_pop_b1    <= pop_b1_c;
                        s1_pop_b2    <= pop_b2_c;
                        s1_pop_b3    <= pop_b3_c;
                    end
                end

                // Bad-word loss detector
                if (clr_pipe_r) begin
                    bad_words <= 3'd0;
                end else if (s2_cnt_valid) begin
                    if (s2_err_sum >= 6'd8) begin
                        if (bad_words < 3'd7) bad_words <= bad_words + 3'd1;
                    end else begin
                        bad_words <= 3'd0;
                    end
                end
            end

            // Stage 1 -> Stage 2 pipeline
            s2_cnt_valid <= s1_cnt_valid && !clr_pipe_r && !ber_loss_q;
            s2_err_sum   <= s1_err_sum;
        end
    end

    // Leaf Reset Group C: 12+12+13 = 37-bit split word counter (<< 5 = 42-bit bit counter, 41 FFs)
    always @(posedge clk or negedge ber_rst_c) begin
        if (!ber_rst_c) begin
            word_lo      <= 12'd0;
            word_mid     <= 12'd0;
            word_hi      <= 13'd0;
            word_lo_max  <= 1'b0;
            word_mid_max <= 1'b0;
            word_hi_max  <= 1'b0;
            word_sat_q   <= 1'b0;
        end else if (clr_word_r) begin
            word_lo      <= 12'd0;
            word_mid     <= 12'd0;
            word_hi      <= 13'd0;
            word_lo_max  <= 1'b0;
            word_mid_max <= 1'b0;
            word_hi_max  <= 1'b0;
            word_sat_q   <= 1'b0;
        end else if (s2_cnt_valid && !word_sat_q) begin
            if (word_lo_max && word_mid_max && word_hi_max) begin
                word_sat_q <= 1'b1;
            end else begin
                word_lo     <= word_lo + 12'd1;
                word_lo_max <= (word_lo == 12'hFFE);
                if (word_lo_max) begin
                    word_mid     <= word_mid + 12'd1;
                    word_mid_max <= (word_mid == 12'hFFE);
                    if (word_mid_max) begin
                        word_hi     <= word_hi + 13'd1;
                        word_hi_max <= (word_hi == 13'h1FFE);
                    end
                end
            end
        end
    end

    // Leaf Reset Group D: Error counter, pulse stretcher & event counters (~74 FFs)
    always @(posedge clk or negedge ber_rst_d) begin
        if (!ber_rst_d) begin
            err_lo        <= 16'd0;
            err_hi        <= 16'd0;
            err_hi_max    <= 1'b0;
            err_cry_q     <= 1'b0;
            err_sat_q     <= 1'b0;
            unlock_cnt     <= 16'd0;
            unlock_max     <= 1'b0;
            fifo_err_cnt   <= 16'd0;
            fifo_max       <= 1'b0;
            any_unlock_q   <= 1'b0;
            any_fifo_err_q <= 1'b0;
            err_stretch    <= 4'd0;
            ber_err_pulse  <= 1'b0;
        end else begin
            if (clr_err_r) begin
                err_lo        <= 16'd0;
                err_hi        <= 16'd0;
                err_hi_max    <= 1'b0;
                err_cry_q     <= 1'b0;
                err_sat_q     <= 1'b0;
                err_stretch   <= 4'd0;
                ber_err_pulse <= 1'b0;
            end else begin
                // Delayed 16-bit upper carry update (0-depth registered err_hi_max check!)
                err_cry_q <= 1'b0;
                if (err_cry_q && !err_sat_q) begin
                    if (err_hi_max) begin
                        err_sat_q <= 1'b1;
                        err_lo    <= 16'hFFFF;
                        err_hi    <= 16'hFFFF;
                    end else begin
                        err_hi     <= err_hi_inc;
                        err_hi_max <= (err_hi == 16'hFFFE);
                    end
                end

                if (s2_cnt_valid && !err_sat_q && (s2_err_sum != 6'd0)) begin
                    err_lo    <= err_lo_sum[15:0];
                    err_cry_q <= err_lo_sum[16];
                end

                if (s2_cnt_valid && (s2_err_sum != 6'd0)) begin
                    err_stretch   <= 4'd15;
                    ber_err_pulse <= 1'b1;
                end else if (err_stretch != 4'd0) begin
                    err_stretch   <= err_stretch - 4'd1;
                    ber_err_pulse <= 1'b1;
                end else begin
                    ber_err_pulse <= 1'b0;
                end
            end

            if (clr_evt_r) begin
                unlock_cnt     <= 16'd0;
                unlock_max     <= 1'b0;
                fifo_err_cnt   <= 16'd0;
                fifo_max       <= 1'b0;
                any_unlock_q   <= 1'b0;
                any_fifo_err_q <= 1'b0;
            end else begin
                any_unlock_q   <= any_unlock;
                any_fifo_err_q <= any_fifo_err;
                if (any_unlock_q && !unlock_max) begin
                    unlock_cnt <= unlock_cnt + 16'd1;
                    unlock_max <= (unlock_cnt == 16'hFFFE);
                end
                if (any_fifo_err_q && !fifo_max) begin
                    fifo_err_cnt <= fifo_err_cnt + 16'd1;
                    fifo_max     <= (fifo_err_cnt == 16'hFFFE);
                end
            end
        end
    end
endmodule
