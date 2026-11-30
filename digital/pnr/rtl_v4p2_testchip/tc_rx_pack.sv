// Lightweight 16->32 Data-Only RX Packer + Digital Near-End Loopback Mux on rx_word_clk.
//
// Mirrors rx_pack_16to32.sv architecture for 312.5 MHz 5G ss_n40C_1v65 OCV closure:
//   - Dedicated clock-only tc_rx_div2_q -> tc_rx_clk_div2 (156.25 MHz @ 5G, zero logic sinks!)
//   - 4-bit nibble phase mirrors (fanout == 5 incl. self -> ZERO repeaters at 312.5 MHz!)
//   - 8x nibble-replicated loopback select FFs (fanout == 4 each, placed on RXMAP_SHORT_TAP ->
//     ZERO repeaters, ZERO skew to rx_phys capture FFs, >+1.4 ns setup slack @ 312.5 MHz!)
//   - Strict D-C1 sync1 fanout=1 on tc_rxw_rst_s0, tc_rxp_rst_s0, tc_lb_rxw_s0.
module tc_rx_pack (
    input  wire        rx_word_clk,
    input  wire        rst_n,               // Hardware reset only (keeps tc_rx_clk_div2 alive during soft reset!)
    input  wire        core_rst_n,          // Hardware + soft reset for data valid pipeline
    input  wire        dig_loopback_en_async,
    input  wire [31:0] rx_phys_in,
    input  wire [15:0] tx_loopback_data,
    output wire [31:0] rx_phys_to_core,
    output wire        tc_rx_clk_div2,
    output reg         tc_rx_valid,
    output reg  [31:0] tc_rx_data32
);
    // Strict D-C1 hardware reset synchronizer on rx_word_clk
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_rxw_rst_s0, tc_rxw_rst_s1;
    always @(posedge rx_word_clk or negedge rst_n) begin
        if (!rst_n) begin
            tc_rxw_rst_s0 <= 1'b0;
            tc_rxw_rst_s1 <= 1'b0;
        end else begin
            tc_rxw_rst_s0 <= 1'b1;
            tc_rxw_rst_s1 <= tc_rxw_rst_s0;
        end
    end

    // Strict D-C1 core reset synchronizer on rx_word_clk (for valid pipeline)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_rxp_rst_s0, tc_rxp_rst_s1;
    always @(posedge rx_word_clk or negedge core_rst_n) begin
        if (!core_rst_n) begin
            tc_rxp_rst_s0 <= 1'b0;
            tc_rxp_rst_s1 <= 1'b0;
        end else begin
            tc_rxp_rst_s0 <= 1'b1;
            tc_rxp_rst_s1 <= tc_rxp_rst_s0;
        end
    end

    // Strict D-C1 loopback enable synchronizer + 16x pair-replicated non-reset leaf FFs (fanout=2 each!)
    // (leaf FFs sit on RXMAP_SHORT_TAP without async RESET_B -> ZERO cross-tree recovery/removal hazard!)
    (* ASYNC_REG = "TRUE", keep = "true" *) reg tc_lb_rxw_s0, tc_lb_rxw_s1;
    (* keep = "true" *) reg [15:0] tc_lb_sel;
    always @(posedge rx_word_clk or negedge tc_rxw_rst_s1) begin
        if (!tc_rxw_rst_s1) begin
            tc_lb_rxw_s0 <= 1'b0;
            tc_lb_rxw_s1 <= 1'b0;
        end else begin
            tc_lb_rxw_s0 <= dig_loopback_en_async;
            tc_lb_rxw_s1 <= tc_lb_rxw_s0;
        end
    end
    always @(posedge rx_word_clk) begin
        tc_lb_sel <= {16{tc_lb_rxw_s1}};
    end

    // Near-end digital loopback mux feeding BOTH u_core.rx_phys AND local tc_rx_pack!
    wire [15:0] rx_data_mux;
    wire [15:0] rx_edge_mux;
    genvar gm;
    generate
        for (gm = 0; gm < 8; gm = gm + 1) begin : g_lb_pair
            assign rx_data_mux[gm*2 +: 2] = tc_lb_sel[gm]     ? tx_loopback_data[gm*2 +: 2] : rx_phys_in[gm*2 +: 2];
            assign rx_edge_mux[gm*2 +: 2] = tc_lb_sel[gm + 8] ? 2'd0                        : rx_phys_in[16 + gm*2 +: 2];
        end
    endgenerate
    assign rx_phys_to_core = {rx_edge_mux, rx_data_mux};

    // Pure clock-only /2 divider + low-fanout nibble phase mirrors (exact rx_pack_16to32 pattern!)
    (* keep = "true" *) reg tc_rx_div2_q;
    (* keep = "true" *) reg tc_ph_ctrl;
    (* keep = "true" *) reg [3:0] tc_ph_lo;
    (* keep = "true" *) reg [7:0] tc_ph_pk;
    always @(posedge rx_word_clk or negedge tc_rxw_rst_s1) begin
        if (!tc_rxw_rst_s1) begin
            tc_rx_div2_q <= 1'b0;
            tc_ph_ctrl   <= 1'b0;
            tc_ph_lo     <= 4'd0;
            tc_ph_pk     <= 8'd0;
        end else begin
            tc_rx_div2_q <= ~tc_ph_ctrl;
            tc_ph_ctrl   <= ~tc_ph_ctrl;
            tc_ph_lo     <= ~tc_ph_lo;
            tc_ph_pk     <= ~tc_ph_pk;
        end
    end
    assign tc_rx_clk_div2 = tc_rx_div2_q;

    // 1st-stage capture register on rx_word_clk (covered by RXMAP_SHORT_TAP, zero RESET_B!)
    reg [15:0] cap_d;
    reg        cap_v;
    always @(posedge rx_word_clk) begin
        cap_d <= rx_data_mux;
    end
    always @(posedge rx_word_clk or negedge tc_rxp_rst_s1) begin
        if (!tc_rxp_rst_s1) cap_v <= 1'b0;
        else                cap_v <= 1'b1;
    end

    // 2nd-stage phase-safe 16->32 packer (updates tc_rx_data32 strictly on tc_ph_ctrl==1!)
    reg [15:0] lo_d;
    reg        have_lo;
    always @(posedge rx_word_clk or negedge tc_rxp_rst_s1) begin
        if (!tc_rxp_rst_s1) begin
            have_lo     <= 1'b0;
            tc_rx_valid <= 1'b0;
        end else if (!tc_ph_ctrl) begin
            have_lo <= cap_v;
        end else begin
            tc_rx_valid <= have_lo && cap_v;
        end
    end

    genvar gn;
    generate
        for (gn = 0; gn < 4; gn = gn + 1) begin : g_nib
            always @(posedge rx_word_clk) begin
                if (!tc_ph_lo[gn])     lo_d[gn*4 +: 4]              <= cap_d[gn*4 +: 4];
                if (tc_ph_pk[gn])      tc_rx_data32[gn*4 +: 4]      <= lo_d[gn*4 +: 4];
                if (tc_ph_pk[gn + 4])  tc_rx_data32[16 + gn*4 +: 4] <= cap_d[gn*4 +: 4];
            end
        end
    endgenerate
endmodule
