(
ServerOptions.inDevices.do { |x| ("IN:" ++ x).postln };
ServerOptions.outDevices.do { |x| ("OUT:" ++ x).postln };
0.exit;
)
