module tb_adder;
  reg [3:0] a, b;
  wire [4:0] y;
  integer i, j;

  adder dut(.a(a), .b(b), .y(y));

  initial begin
    for (i = 0; i < 16; i = i + 1) begin
      for (j = 0; j < 16; j = j + 1) begin
        a = i[3:0];
        b = j[3:0];
        #1;
        if (y !== (i + j)) begin
          $display("FAIL a=%0d b=%0d expected=%0d got=%0d", i, j, i + j, y);
          $fatal(1);
        end
      end
    end
    $display("PASS");
    $finish;
  end
endmodule
