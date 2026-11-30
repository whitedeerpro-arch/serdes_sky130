// Static Atomic Snapshot Register Bank for prbs32_chk_ber42 (173 non-reset dfxtp FFs).
// Separated so Yosys can map these 1-level static snapshot FFs (updated only on rare SPI
// ber_snap_tog pulses) to compact _1 cells (~2,500 um^2 saved) while keeping the 156.25 MHz
// PRBS checker & BER accumulator 100% on fast _2+ cells!
module ber_snap_bank (
    input  wire               clk,
    input  wire               snap_en_word,
    input  wire               snap_en_err,
    input  wire               snap_en_evt,
    input  wire               snap_en_cdr,
    input  wire               snap_en_rxw,
    input  wire [36:0]        in_word_cnt,
    input  wire [31:0]        in_err_cnt,
    input  wire [15:0]        in_unlock_cnt,
    input  wire [15:0]        in_fifo_err_cnt,
    input  wire signed [16:0] in_freq_q,
    input  wire signed [22:0] in_debt_q,
    input  wire [31:0]        in_rx_word,
    output reg  [36:0]        snap_word_q,
    output reg  [31:0]        snap_err_q,
    output reg  [15:0]        snap_unlock_q,
    output reg  [15:0]        snap_fifo_err_q,
    output reg  signed [16:0] snap_freq_r,
    output reg  signed [22:0] snap_debt_r,
    output reg  [31:0]        snap_rx_word_r
);
    always @(posedge clk) begin
        if (snap_en_word) begin
            snap_word_q <= in_word_cnt;
        end
        if (snap_en_err) begin
            snap_err_q <= in_err_cnt;
        end
        if (snap_en_evt) begin
            snap_unlock_q   <= in_unlock_cnt;
            snap_fifo_err_q <= in_fifo_err_cnt;
        end
        if (snap_en_cdr) begin
            snap_freq_r <= in_freq_q;
            snap_debt_r <= in_debt_q;
        end
        if (snap_en_rxw) begin
            snap_rx_word_r <= in_rx_word;
        end
    end
endmodule
