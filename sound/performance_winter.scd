// Winter 演奏引擎。实时 OSC 与离线乐谱共用此文件。直接试听请运行同目录 winter_demo.scd。
// A/B 后缀表示交替写入的两组音高缓存，与演奏者 A/B 无关。
// 写入顺序：先写频率和权重，最后在同一 OSC bundle 切换 voicingBank / 触发 noteTrigger。

~winterPartials = Array.fill(6, { |i| (i+1) ** -1.65 });

~winterBrightness = {
    var groups = Lag.kr(\musicGroups.kr([1,1,1,1]), 0.35);
    var shade = (groups[1] / groups[0].max(0.18)).clip(1, 5.6);
    var association = \associationBrightness.kr(0);
    var continuous = \continuousBrightness.ir(0);
    var brightness = Select.kr(continuous, [
        ((shade-1) / ((1/0.18)-1)).clip(0,1) * association,
        Lag.kr(\alphaBrightness.kr(0.5).clip(0,1), 0.45)
    ]);
    [brightness, Select.kr(association.max(continuous), [shade.sqrt, 1])]
};

~winterWeights = { |brightness, woodwind|
    var tilt = \previewHarmonicTilt.ir(0);
    var base = ~winterPartials;
    var bright = [0.65, 0.56, 0.42, 0.30, 0.25, 0.19].collect({ |w, i| w * ((i+1) ** tilt) });
    var weights;
    // Only the synthetic B defines this optional timbre.
    if(woodwind.notNil) {
        base = Select.kr(woodwind, [base, [1, 0.12, 0.32, 0.045, 0.09, 0.02]]);
        bright = Select.kr(woodwind, [bright, [0.67, 0.41, 0.80, 0.13, 0.31, 0.08]]);
    };
    weights = base + ((bright-base) * brightness);
    weights * (base.squared.sum / weights.squared.sum).sqrt
};

~winterFrequencies = { |bank|
    Select.kr(bank, [\voiceFrequenciesA.kr(65.41!6), \voiceFrequenciesB.kr(65.41!6)])
};

// 每个和弦音内六个分音各自缓慢漂移。各音也错开相位和速率，同一音位的尾音槽共用这组 LFO。
~winterDrift = { |lane, amount|
    Array.fill(6, { |i|
        var rate = 0.019 + (i * 0.0067) + (lane * 0.0013);
        var phase = ((lane*1.91) + (i*2.39)) % 2pi;
        var cents = SinOsc.kr(rate, phase, (3+i) * amount);
        2 ** (cents / 1200)
    })
};

~winterTone = { |frequency, partials, ratios|
    var f = frequency.clip(40,1400);
    Mix(Array.fill(6, { |i| SinOsc.ar(f * (i+1) * ratios[i], 0, partials[i]) }))
};

~winterBowedVibraphoneTone = { |frequency, target, brightness, ratio|
    // 按目标音锁定采样。滑音只调播放速度，经过相邻采样的分界时也能连贯。
    var boundaries = Array.fill(~winterSampleRoots.size-1, { |i|
        (~winterSampleRoots[i] * ~winterSampleRoots[i+1]).sqrt
    });
    var index = Mix(boundaries.collect({ |threshold| target > threshold }));
    var buf = Select.kr(index, ~winterSampleBuffers);
    var rate = frequency.clip(40,1400) / Select.kr(index, ~winterSampleRoots) * BufRateScale.kr(buf) * ratio;
    var recorded = BufRd.ar(1, buf, Phasor.ar(0, rate, 0, BufFrames.kr(buf)), 1, 4);
    var soft = LPF.ar(recorded, ((frequency*4)+650).clip(900,6000));
    soft + ((recorded-soft) * brightness)
};

~winterFilter = { |tone, cutoff|
    RLPF.ar(tone, cutoff.clip(500,7500), \resonanceQ.kr(1.1).clip(0.7,2).reciprocal)
};

// 每层只有一套延迟反馈和一台混响，所有旧音共享其尾音。
// dry 同时直达混音和混响发送；echo 同时进入两路，delayMix=0 时两路均无回声。
~winterRoom = { |dry, delayTimes, echoLP, roomLP, sendExtra=0, returnLevel=1|
    var feedback = LocalIn.ar(2);
    var echo = DelayC.ar(dry + (feedback.reverse * 0.35), 0.7, delayTimes);
    var direct, wet;
    echo = LPF.ar(HPF.ar(echo, \delayHighpassHz.kr(180).clip(40,1000)), echoLP)
        * Lag.kr(\delayMix.kr(1).clip(0,1), 0.03);
    LocalOut.ar(echo);
    echo = echo * 0.32;
    wet = GVerb.ar((dry + echo + sendExtra).sum * 0.5, 60, \reverbTime.kr(9).clip(0.2,30),
        0.65, 0.5, 30, 0, 0.12, 0.65, 80);
    wet = LPF.ar(HPF.ar(wet, \reverbHighpassHz.kr(150).clip(40,1000)), roomLP) * returnLevel;
    direct = dry + (echo * returnLevel);
    [direct, wet]
};

~winterOutput = { |signal|
    var alive = LagUD.kr(\transportAlive.kr(1), 0.15, 0.5);
    var unmuted = LagUD.kr(1 - \sensorMuted.kr(0), 0.15, 0.5);
    var level = LeakDC.ar(signal) * \outputTrim.kr(0.42) * alive * unmuted;
    Out.ar(\out.kr(0), Limiter.ar(level, \rolePeakLimit.kr(0.7)))
};

~winterRoomMix = { |dry, wet|
    XFade2.ar(dry, wet, Lag.kr(\reverbMix.kr(0.4).clip(0,1), 0.03) * 2 - 1)
};

// Layer A — 一个槽是一整个和弦。起音时锁定音高、音量和力度；换区时两槽同时淡入淡出。
~winterGround = { |name, blinkEnabled=false|
    SynthDef(name, {
        var gate = \gate.kr(1), bank = \voicingBank.kr(0);
        var freqs = ~winterFrequencies.(bank);
        var gains = Select.kr(bank, [\voiceWeightsA.kr([1,1,1,1,0,0]), \voiceWeightsB.kr([1,1,1,1,0,0])]);
        var color = ~winterBrightness.(), partials = ~winterWeights.(color[0]);
        var cutoff = \cutoffHz.kr(1800) * color[1];
        var ratios = Array.fill(6, { |n| ~winterDrift.(n, \driftAmount.kr(1).clip(0,1)) });
        // 中心 2449 Hz，半功率带宽约 1500–4000 Hz。音量在下方由力度和包络继续衰减。
        var breath = BPF.ar(PinkNoise.ar, 2449, 1.02) * \breathLevel.kr(0.075).clip(0,0.15);
        var trigger = (Changed.kr(bank) + Impulse.kr(0)) * \chordEnabled.kr(1) * gate;
        var morph = \voicingCrossfade.kr(1.3).max(0.008);
        var step = 0, lowest = 0, epoch, roomLevel = 1, count, current, attack, release;
        var voices, raw, lift, tape, room, signal, eq;
        if(blinkEnabled) {
            step = \driftStep.tr(0) * gate;
            lowest = \driftLowest.tr(0) * step;
            epoch = PulseCount.kr(step);
            trigger = trigger.max(step);
            roomLevel = Ramp.kr(1 - (0.7 * \driftFocus.kr(0)), 0.025);
        };
        count = PulseCount.kr(trigger);
        current = (count-1) % 6;
        attack = Select.kr(count > 1, [\chordAttack.kr(2.5), morph]);
        release = Select.kr(gate > 0, [\chordRelease.kr(6), morph]);
        if(blinkEnabled) {
            attack = Select.kr(step, [attack, \driftAttack.kr(0.02)]);
            release = Select.kr(step, [release, \chordRelease.kr(6)]);
        };
        voices = Array.fill(6, { |slot|
            var active = (current-slot).abs < 0.5, hit = trigger * active;
            var pitches = Latch.kr(freqs, hit), weights = Latch.kr(gains, hit);
            var strength = Latch.kr(\strikeStrength.kr(1).clip(0,1), hit);
            var gain = \chordSlotGain.kr(1).clip(0,1) * Select.kr(\normalizeChord.ir(0),
                [1, 2 / weights.squared.sum.max(1).sqrt]);
            var env = EnvGen.kr(Env.adsr(Latch.kr(attack, hit), 2, 0.9, release, curve: \sine),
                active * gate * (count > 0));
            var contour = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            var handoff = 1, tone, panned;
            // A's channel chords have four to six notes in every playback mode.
            tone = Mix.fill(6, { |n| ~winterTone.(pitches[n], partials, ratios[n]) * weights[n] }) * 0.5;
            tone = ~winterFilter.(tone, cutoff * (1 + (contour * 0.3)));
            // 气流与音共用起落包络；弱奏的气流额外变轻。全层共用一个带通粉噪声源。
            tone = tone + (breath * strength * (0.3 + (0.7 * contour)) * weights.abs.sum.clip(0,1));
            if(blinkEnabled) { handoff = Ramp.kr((Latch.kr(epoch, hit)-epoch).abs < 0.5, 0.008) };
            panned = Pan2.ar(tone * env * strength * gain * handoff, (slot%3-1)*0.25);
            if(blinkEnabled) { panned ++ (panned * Latch.kr(lowest, hit)) } { panned }
        });
        raw = Mix(voices);
        lift = if(blinkEnabled) { raw.copyRange(2,3) } { 0 };
        // 先轻推饱和，再压暗高频。饱和在输出衰减之前才会产生可听的泛音。
        tape = LPF.ar(((raw.copyRange(0,1) + (lift*0.07)) * 0.65).tanh / 0.65, 3600) * 0.018;
        room = ~winterRoom.(tape, [0.45,0.65], 2400, 3400, lift * 0.00324, roomLevel);
        signal = ~winterRoomMix.(room[0], room[1]);
        eq = BPeakEQ.ar(signal, 650, \chordEqRq.kr(1.2).clip(0.1,3), \chordEqDb.kr(-2.5).clip(-12,0));
        signal = Select.ar(\liminalMix.ir(0), [signal, eq]);
        ~winterOutput.(signal);
    })
};

// Layer B — 每拍只触发一个音；多个槽只用来保存尾音。固定包络的旧乐谱最多需要 36 槽。
~winterMotives = { |name, blinkEnabled=false, source=\winter|
    SynthDef(name, {
        var gate = \gate.kr(1), bank = \voicingBank.kr(0);
        var target = ~winterFrequencies.(bank)[0].clip(40,1400);
        var trigger = \noteTrigger.tr(0) * gate;
        var count = PulseCount.kr(trigger), current = (count-1) % 36;
        var previous = Delay1.kr(Latch.kr(target, trigger));
        var interval = \noteInterval.kr(0), adaptive = interval > 0;
        var atk = \noteAttack.kr(0.35), rel = \noteRelease.kr(2.2);
        var attack = Select.kr(adaptive, [atk, (interval*0.3).min(atk)]);
        var decay = Select.kr(adaptive, [1, (interval*0.6).min(1)]);
        var release = Select.kr(adaptive, [rel, (interval * \noteReleaseRatio.ir(2.5)).min(rel)]);
        var glide = \voicingCrossfade.kr(0.04).clip(0.001,0.25);
        var color = ~winterBrightness.(), liminal = \liminalMix.ir(0);
        var woodwind = 0, makeTone, neighbor, tremble, fade, duration = 0;
        var mono, follower, filtered, dry, room, diffuse, signal;
        // 在构建 SynthDef 时选音源。采样版本只计算它用到的一个漂移量。
        if(source == \bowedVibraphone) {
            var ratio = 2 ** (SinOsc.kr(0.06, 1.2, 4 * liminal) / 1200);
            makeTone = { |freq, dest| ~winterBowedVibraphoneTone.(freq, dest, color[0], ratio) };
        } {
            var partials, ratios = ~winterDrift.(0, liminal);
            woodwind = \woodwind.ir(0);
            partials = ~winterWeights.(color[0], woodwind);
            makeTone = { |freq| ~winterTone.(freq, partials, ratios) };
        };
        if(blinkEnabled) {
            var pitch;
            tremble = \trembleTrigger.tr(0) * gate;
            duration = \trembleDuration.kr(0.12).max(0.008);
            fade = \trembleFade.kr(0.02).clip(0.002, duration*0.5);
            pitch = Latch.kr(\trembleFrequency.kr(440), tremble).clip(40,1400);
            neighbor = makeTone.(pitch, pitch); // 单音邻音，全层只需一个音源。
        };
        mono = Mix.fill(36, { |slot|
            var active = (current-slot).abs < 0.5, hit = trigger * active;
            var pitch = Latch.kr(target, hit);
            var start = Latch.kr(Select.kr(count > 1, [target, previous]), hit).clip(40,1400);
            var progress = (Sweep.kr(hit) / glide).clip(0,1);
            var freq = start * ((pitch.clip(40,1400) / start) ** progress);
            var timed = Trig1.kr(hit, 1.6) * Select.kr(\releaseOnNextNote.kr(0), [1, active]);
            var syncHold = Trig1.kr(hit, interval.min(1.6) + duration) * active;
            var hold = Select.kr(Latch.kr(adaptive, hit), [timed, syncHold]) * gate;
            var env = EnvGen.kr(Env.adsr(Latch.kr(attack, hit), Latch.kr(decay, hit), 0.85,
                Latch.kr(release, hit), curve: \sine), hold);
            var tone = makeTone.(freq, pitch);
            if(blinkEnabled) {
                var blend = EnvGen.ar(Env([0,1,1,0], [fade, duration-(2*fade), fade], \lin), tremble * active);
                tone = tone + ((neighbor-tone) * blend);
            };
            tone * env
        });
        // 从干声读力度。强音打开低通，尾音随之变暗；回声不会再次顶开滤波器。
        follower = Amplitude.kr(mono, 0.025, 0.18).clip(0,1);
        if(source != \bowedVibraphone) {
            var air = BPF.ar(Hasher.ar(Phasor.ar(0,1,0,1048576)), 1900 + (color[0]*650), 0.75);
            mono = mono + (air * follower * 0.18 * woodwind);
        };
        filtered = ~winterFilter.(mono, \cutoffHz.kr(2400) * color[1] * (0.78 + (0.95 * follower)));
        dry = Pan2.ar(filtered * 0.009, 0.08);
        room = ~winterRoom.(dry, [0.31,0.47], 4600, 6200);
        diffuse = AllpassC.ar(room[1], 0.04, [0.013,0.023], 0.12);
        signal = ~winterRoomMix.(room[0], diffuse);
        signal = Select.ar(liminal, [signal, BPeakEQ.ar(HPF.ar(signal, 250), 510, 1.15, -2.5)]);
        ~winterOutput.(signal);
    })
};

// 兼容实时演奏、旧录制和离线导出的构建入口。角色只在构建时选择一次。
~winterField = { |name, role, blinkEnabled=false, source=\winter|
    switch(role,
        \A, { ~winterGround.(name, blinkEnabled) },
        \B, { ~winterMotives.(name, blinkEnabled, source) },
        { Error("Unknown Winter role: " ++ role).throw })
};
