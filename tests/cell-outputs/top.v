module BUFFD(I, Z); input I; output Z; assign Z = I; endmodule
module INVD(I, ZN); input I; output ZN; assign ZN = ~I; endmodule
module ND2D(A1, A2, ZN); input A1, A2; output ZN; assign ZN = ~(A1 & A2); endmodule
module DFQD(D, CP, Q); input D, CP; output reg Q; always @(posedge CP) Q <= D; endmodule
module top(input clk, input a, input b, output q);
  wire n1, n2, n3, n4, n5, n6, n7, n8;
  wire [3:0] n;
  BUFFD u1(.I(a), .Z(n1));
  BUFFD u2(.I(n1), .Z(n2));            // a chain of buffers
  INVD  u3(.I(a), .ZN(n3));
  INVD  u4(.I(a), .ZN(n4));            // the same inverter twice
  ND2D  u5(.A1(a), .A2(b), .ZN(n5));
  ND2D  u6(.A1(a), .A2(b), .ZN(n6));   // the same gate twice
  BUFFD u8(.I(n5), .Z(n[2]));          // a buffer into a bit of a bus
  ND2D  u7(.A1(n2), .A2(n[2]), .ZN(n7));
  DFQD  f1(.D(n7 ^ n3 ^ n4 ^ n6), .CP(clk), .Q(n8));
  BUFFD u9(.I(n8), .Z(q));
endmodule
