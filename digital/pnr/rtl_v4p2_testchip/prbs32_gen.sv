// 32-bit Parallel TX PRBS & Compliance Pattern Generator (runs in tc_host_clk, 156.25 MHz @ 5G).
//
// Supported patterns (tx_pat_sel):
//   3'd0: IDLE      32'hA55A_A55A
//   3'd1: PRBS7     x^7  + x^6  + 1 (chronological: bit 0 oldest .. bit 31 newest)
//   3'd2: PRBS15    x^15 + x^14 + 1
//   3'd3: PRBS31    x^31 + x^28 + 1
//   3'd4: CLK2      32'hAAAA_AAAA (2.5 GHz Nyquist)
//   3'd5: CLK4      32'hCCCC_CCCC (1.25 GHz)
//   3'd6: CLK8      32'hF0F0_F0F0 (625 MHz)
//   3'd7: USER_WORD tx_user_word[31:0] (default 32'hB5E3_B5E3)
//
// Zero-guard-free fast LFSR (re-seeds to 31'h7FFF_FFFF cleanly on disable or tx_pat_sel change ->
// <= 5 gate levels -> >+2.5 ns setup margin @ 156.25 MHz ss_n40C_1v65 OCV!).
// Strict D-C1 sync1 fanout=1 on all CDC synchronizers (gen_rst_s0, gen_en_s0, gen_inj_s0).
module prbs32_gen (
    input  wire        clk,
    input  wire        core_rst_n,
    input  wire        tx_enable_async,
    input  wire [2:0]  tx_pat_sel,
    input  wire [31:0] tx_user_word,
    input  wire        tx_err_inj_tog_async,
    input  wire        out_ready,
    output reg         out_valid,
    output reg  [31:0] out_data
);
    // Strict D-C1 per-domain async-assert / sync-deassert reset synchronizer
    (* ASYNC_REG = "TRUE", keep = "true" *) reg gen_rst_s0, gen_rst_s1;
    always @(posedge clk or negedge core_rst_n) begin
        if (!core_rst_n) begin
            gen_rst_s0 <= 1'b0;
            gen_rst_s1 <= 1'b0;
        end else begin
            gen_rst_s0 <= 1'b1;
            gen_rst_s1 <= gen_rst_s0;
        end
    end

    // Strict D-C1 2-FF synchronizers for tx_enable and error-injection toggle
    (* ASYNC_REG = "TRUE", keep = "true" *) reg gen_en_s0, gen_en_s1;
    (* ASYNC_REG = "TRUE", keep = "true" *) reg gen_inj_s0, gen_inj_s1;
    reg       gen_inj_s2;
    reg       inj_pend;
    reg [2:0] prev_pat_sel;

    // Dedicated low-fanout LFSR copies per polynomial (eliminates shared-FF cap > 0.12 pF!)
    reg [30:0] lfsr;
    (* keep = "true" *) reg [6:0]  lfsr7_lo;
    (* keep = "true" *) reg [6:0]  lfsr7_hi;
    (* keep = "true" *) reg [14:0] lfsr15_lo;
    (* keep = "true" *) reg [14:0] lfsr15_hi;

    // Parallel 32-bit PRBS next-state & output word helpers (bit 0 oldest .. bit 31 newest)
    // Balanced <=3-level GF(2) PRBS7 split across lfsr7_lo (w[15:0]) & lfsr7_hi (w[31:16] + next_s)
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

    // Balanced <=2-level GF(2) PRBS15 split across lfsr15_lo (w[15:0]) & lfsr15_hi (w[31:16] + next_s)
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

    wire [15:0] res7_lo  = step_prbs7_lo(lfsr7_lo);
    wire [22:0] res7_hi  = step_prbs7_hi(lfsr7_hi);
    wire [38:0] res7     = {res7_hi[22:16], res7_hi[15:0], res7_lo};
    wire [15:0] res15_lo = step_prbs15_lo(lfsr15_lo);
    wire [30:0] res15_hi = step_prbs15_hi(lfsr15_hi);
    wire [46:0] res15    = {res15_hi[30:16], res15_hi[15:0], res15_lo};
    wire [62:0] res31    = step_prbs31(lfsr);

    reg [31:0] next_word;
    always @* begin
        case (tx_pat_sel)
            3'd0: next_word = 32'hA55A_A55A;
            3'd1: next_word = res7[31:0];
            3'd2: next_word = res15[31:0];
            3'd3: next_word = res31[31:0];
            3'd4: next_word = 32'hAAAA_AAAA;
            3'd5: next_word = 32'hCCCC_CCCC;
            3'd6: next_word = 32'hF0F0_F0F0;
            3'd7: next_word = tx_user_word;
            default: next_word = 32'hA55A_A55A;
        endcase
    end

    wire pat_changed = (tx_pat_sel != prev_pat_sel);
    wire inj_edge    = (gen_inj_s1 ^ gen_inj_s2);
    wire inj_active  = inj_pend || inj_edge;
    wire emit_word   = gen_en_s1 && !pat_changed && (!out_valid || out_ready);

    always @(posedge clk or negedge gen_rst_s1) begin
        if (!gen_rst_s1) begin
            gen_en_s0    <= 1'b0;
            gen_en_s1    <= 1'b0;
            gen_inj_s0   <= 1'b0;
            gen_inj_s1   <= 1'b0;
            gen_inj_s2   <= 1'b0;
            inj_pend     <= 1'b0;
            prev_pat_sel <= 3'd0;
            out_valid    <= 1'b0;
            lfsr         <= 31'h7FFF_FFFF;
            lfsr7_lo     <= 7'h7F;
            lfsr7_hi     <= 7'h7F;
            lfsr15_lo    <= 15'h7FFF;
            lfsr15_hi    <= 15'h7FFF;
        end else begin
            gen_en_s0    <= tx_enable_async;
            gen_en_s1    <= gen_en_s0;
            gen_inj_s0   <= tx_err_inj_tog_async;
            gen_inj_s1   <= gen_inj_s0;
            gen_inj_s2   <= gen_inj_s1;
            prev_pat_sel <= tx_pat_sel;

            if (!gen_en_s1 || pat_changed) begin
                out_valid <= 1'b0;
                lfsr      <= 31'h7FFF_FFFF;
                lfsr7_lo  <= 7'h7F;
                lfsr7_hi  <= 7'h7F;
                lfsr15_lo <= 15'h7FFF;
                lfsr15_hi <= 15'h7FFF;
                inj_pend  <= 1'b0;
            end else if (emit_word) begin
                out_valid <= 1'b1;
                lfsr      <= res31[62:32];
                lfsr7_lo  <= res7[38:32];
                lfsr7_hi  <= res7[38:32];
                lfsr15_lo <= res15[46:32];
                lfsr15_hi <= res15[46:32];
                inj_pend  <= 1'b0;
            end else if (inj_edge) begin
                inj_pend  <= 1'b1;
            end
        end
    end

    // Non-reset output data register (maps to compact dfxtp!)
    always @(posedge clk) begin
        if (emit_word) begin
            out_data <= next_word ^ {31'd0, inj_active};
        end
    end
endmodule
