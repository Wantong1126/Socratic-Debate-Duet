// 在 SuperCollider IDE 打开本文件，把光标放进括号内，按 Ctrl+Enter（macOS 用 Cmd+Enter）。
// A 持续 Fmaj9，每八小节切换 B 的算法，最后留十秒收尾。执行 ~winterRegion.(4) 可接管自动巡演。
// 0..5 对应 F3 / F4 / C3 / C4 / P3 / P4。请求在下一个四拍边界生效，最后一次请求优先。
(
var dir = thisProcess.nowExecutingPath.dirname;
var cfg = (dir.dirname +/+ "config/first_live.json").parseJSONFile;
var settings = cfg["motive_arp"], chord = cfg["groups_A"][0].collect(_.asInteger);
var samples = dir +/+ "samples/bowed_vibraphone";
var manifest = (samples +/+ "manifest.json").parseJSONFile;
var requested, region, lastBar, tick, routine;
var buffers, a, b, cleanup, beatSeconds = 60 / settings["bpm"].asFloat;
var writeBank = { |node, bank, midi|
    var suffix = ["A", "B"][bank];
    node.setn(("voiceFrequencies" ++ suffix).asSymbol, midi.midicps.extend(6, 65.41));
    node.setn(("voiceWeights" ++ suffix).asSymbol, (1 ! midi.size).extend(6, 0));
};

if(~winterRegion.isNil) {
    (dir +/+ "performance_winter.scd").load;
    (dir +/+ "winter_arp.scd").load;
    tick = ~winterArpClock.(settings["seed"].asInteger, settings["morph_seconds"].asFloat,
        *cfg["frequency_range_hz"].collect(_.asFloat));
    ~winterRegion = { |index| requested = index.asInteger.clip(0,5) };
    cleanup = {
        CmdPeriod.remove(cleanup);
        if(s.serverRunning) {
            [a,b].do { |node| node.tryPerform(\free) };
            buffers.do { |buf| buf.free };
        };
        routine.tryPerform(\stop);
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
            \normalizeChord, 1, \chordSlotGain, 0.8, \outputTrim, cfg["output_trim"].asFloat, \delayMix, 0,
            \chordAttack, 2, \chordRelease, 2.2, \cutoffHz, 2200, \reverbMix, 0.19, \reverbTime, 3.5], s);
        b = Synth(\winterDemoB, [\continuousBrightness, 1, \outputTrim, 16,
            \cutoffHz, 3200, \reverbMix, 0.20, \reverbTime, 3, \beatSeconds, beatSeconds], s);
        s.sync;
        s.bind { writeBank.(a, 1, chord); a.set(\chordEnabled, 1, \voicingBank, 1) };
        routine = Routine({
            (48*4*beatSeconds*100).ceil.asInteger.do { |i|
                var at = i/100, bar = (at / (4*beatSeconds) + 1e-9).floor.asInteger, args;
                if(bar != lastBar) {
                    region = requested ?? { bar.div(8).min(5) }; lastBar = bar;
                };
                args = tick.(at, beatSeconds.reciprocal, region, chord);
                if(args.notNil) { s.bind { b.set(*args) } };
                0.01.wait;
            };
            s.bind { a.set(\gate, 0); b.set(\gate, 0) };
            // 常驻效果继续接收释放段，再给房间留足衰减时间。
            (10 + s.latency).wait;
            { cleanup.value }.defer;
        }).play(SystemClock);
    }, onFailure: { cleanup.value });
} { "Winter demo is playing.".postln };
)
