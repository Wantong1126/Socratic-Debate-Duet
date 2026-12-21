(
// Run after duetMaster. SoundIn goes only to DiskOut, never to any output bus.
~tiesCapture = SynthDef(\tiesCapture, { |buf=900, marker=0|
    var channels = In.ar(0, 2) ++ [SoundIn.ar(0)];
    // Count blocks instead of frames to stay exact in a float for hours.
    var blocks = Phasor.kr(0, 1, 0, 16777216);
    DiskOut.ar(buf, channels);
    SendReply.kr(Changed.kr(marker) + Impulse.kr(2), '/ties/frame',
        [marker, blocks, BlockSize.ir, SampleRate.ir]);
});
)
