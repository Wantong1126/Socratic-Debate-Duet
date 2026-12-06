// 在 SuperCollider IDE 打开本文件，把光标放进括号内，按 Ctrl+Enter（macOS 用 Cmd+Enter）。
// 演示约 24 秒自动收尾。演奏中可单独执行 ~winterRegion.(4) 请求切到第 5 个脑区。
// 0..5 对应 F3 / F4 / C3 / C4 / P3 / P4。请求在下一个四拍边界生效，最后一次请求优先。
(
var dir = thisProcess.nowExecutingPath.dirname;
var cfg = (dir.dirname +/+ "config/first_live.json").parseJSONFile;
var samples = dir +/+ "samples/bowed_vibraphone";
var manifest = (samples +/+ "manifest.json").parseJSONFile;
var requested = 0, region, position = 0, bankA = 0, bankB = 0;
var buffers, a, b, cleanup, clock, beatSeconds = 2/3;
var writeBank = { |node, bank, midi|
    var suffix = ["A", "B"][bank];
    node.setn(("voiceFrequencies" ++ suffix).asSymbol, midi.midicps.extend(6, 65.41));
    node.setn(("voiceWeights" ++ suffix).asSymbol, (1 ! midi.size).extend(6, 0));
};

if(~winterRegion.isNil) {
    (dir +/+ "performance_winter.scd").load;
    ~winterRegion = { |index| requested = index.asInteger.clip(0,5) };
    cleanup = {
        CmdPeriod.remove(cleanup);
        if(s.serverRunning) {
            [a,b].do { |node| node.tryPerform(\free) };
            buffers.do { |buf| buf.free };
        };
        clock.tryPerform(\stop);
        ~winterRegion = nil;
    };
    CmdPeriod.add(cleanup);
    if(s.serverRunning.not) {
        s.options.numWireBufs = s.options.numWireBufs.max(1024);
        s.options.memSize = s.options.memSize.max(65536);
    };
    s.waitForBoot({
        buffers = manifest["samples"].collect { |row| Buffer.read(s, samples +/+ row["file"]) };
        s.sync;
        currentEnvironment.copy.use {
            ~winterSampleBuffers = buffers.collect(_.bufnum);
            ~winterSampleRoots = manifest["samples"].collect { |row| row["root_hz"].asFloat };
            ~winterGround.(\winterDemoA).send(s);
            ~winterMotives.(\winterDemoB, false, \bowedVibraphone).send(s);
        };
        s.sync;
        a = Synth(\winterDemoA, [\chordEnabled, 0, \continuousBrightness, 1, \liminalMix, 1,
            \normalizeChord, 1, \chordSlotGain, 0.8, \outputTrim, 5, \delayMix, 0,
            \chordAttack, 2, \chordRelease, 2.2, \cutoffHz, 2200, \reverbMix, 0.19, \reverbTime, 3.5], s);
        b = Synth(\winterDemoB, [\continuousBrightness, 1, \liminalMix, 1, \outputTrim, 10,
            \cutoffHz, 3200, \reverbMix, 0.20, \reverbTime, 3, \noteAttack, 0.16,
            \noteRelease, 0.75, \noteReleaseRatio, 0.95, \noteInterval, beatSeconds], s);
        s.sync;
        clock = TempoClock.new(1 / beatSeconds);
        Routine({
            24.do { |beat|
                var chord, motive;
                if(beat == 7) { requested = 1 };   // 第 8 拍提出请求，下一小节开始时换区
                if(beat == 15) { requested = 3 };
                s.bind {
                    if((beat % 4 == 0) and: { region != requested }) {
                        region = requested;
                        chord = cfg["groups_A"][region].collect(_.asInteger);
                        bankA = 1-bankA;
                        writeBank.(a, bankA, chord);
                        a.set(\strikeStrength, [0.78, 1, 0.9].wrapAt(region),
                            \chordEnabled, 1, \voicingBank, bankA);
                        position = 0;
                    };
                    if(beat >= 8) {
                        motive = cfg["groups_B"][region];
                        bankB = 1-bankB;
                        writeBank.(b, bankB, [motive.wrapAt(position).asInteger]);
                        b.set(\voicingBank, bankB, \noteTrigger, 1);
                        position = position+1;
                    };
                };
                1.wait;
            };
            s.bind { a.set(\gate, 0); b.set(\gate, 0) };
            // 常驻效果继续接收释放段，再给房间留足衰减时间。
            ((8 + s.latency) / beatSeconds).wait;
            { cleanup.value }.defer;
        }).play(clock);
    }, onFailure: { cleanup.value });
} { "Winter demo is playing.".postln };
)
