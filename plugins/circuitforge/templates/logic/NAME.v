// 4-bit up counter with enable and active-low reset.
module NAME (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       en,
    output reg  [3:0] count,
    output wire       last
);
    always @(posedge clk or negedge rst_n)
        if (!rst_n)  count <= 4'd0;
        else if (en) count <= count + 4'd1;

    assign last = en && (count == 4'd15);
endmodule
