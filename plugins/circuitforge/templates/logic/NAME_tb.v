`timescale 1ns/1ps
// Self-checking: compares the design with a model on every cycle and prints PASS or FAIL.
module NAME_tb;
    reg clk = 0, rst_n = 1, en = 0;
    wire [3:0] count;
    wire last;
    reg [3:0] model = 0;
    integer i, errors = 0;

    NAME dut (.clk(clk), .rst_n(rst_n), .en(en), .count(count), .last(last));

    task cycle(input enable);
        begin
            en = enable;
            #5 clk = 1;
            if (enable) model = model + 1;
            #5 clk = 0;
            #1 if (count !== model || last !== (en && model == 15)) begin
                errors = errors + 1;
                $display("FAIL t=%0t count=%0d expected=%0d last=%b", $time, count, model, last);
            end
        end
    endtask

    initial begin
        $dumpfile("NAME_tb.vcd");
        $dumpvars;
        #2 rst_n = 0;          // a real falling edge, so the reset is seen
        #4 rst_n = 1;
        for (i = 0; i < 20; i = i + 1) cycle(i % 5 != 3);
        if (errors == 0) $display("PASS");
        else             $display("FAIL: %0d wrong cycles", errors);
        $finish;
    end
endmodule
