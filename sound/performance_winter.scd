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

// The reference MP3 latched four slightly drifting copies of C2. Their relative
// phases give each partial its own swell. Apply that envelope to the played chord.
~winterBeating = { |ratios|
    Array.fill(6, { |i|
        var offsets = ratios.keep(4).collect { |row| (row[i]-1) * (65.41*(i+1)) };
        var x = SinOsc.kr(offsets).sum * 0.25, y = SinOsc.kr(offsets, pi/2).sum * 0.25;
        0.24 + (0.76 * (x.squared + y.squared).sqrt.clip(0,1))
    })
};

// Keep the moving sine chord. A quiet, steadier first three partials carry
// the pitch through a trough in the beating, especially at high alpha.
~winterPipePartials = { |partials, brightness, mix|
    var body = [0.115 + (0.115 * brightness), 0.088, 0.108, 0, 0, 0];
    var voiced = (partials * [1, 1, 1, 0.90, 0.76, 0.66]) + body;
    partials + ((voiced - partials) * mix)
};

// One wind supply. The low and middle pipes of each sounding chord colour
// the air separately, so the old wind can die away on its own pitches.
~winterPipeWind = { |noise, bass, middle|
    var centers = [bass * 3, middle * 5, middle * 9].clip(160, 2150);
    BPF.ar(noise, centers, [0.15, 0.22, 0.35], [0.95, 0.9, 0.63]).sum
};

~winterBowedVibraphoneTone = { |frequency, target, brightness, ratio, phaseTap, reset=0, from=0, startFraction=0|
    // 按目标音锁定采样。滑音只调播放速度，经过相邻采样的分界时也能连贯。
    var boundaries = Array.fill(~winterSampleRoots.size-1, { |i|
        (~winterSampleRoots[i] * ~winterSampleRoots[i+1]).sqrt
    });
    var index = Mix(boundaries.collect({ |threshold| target > threshold }));
    var buf = Select.kr(index, ~winterSampleBuffers);
    var rate = frequency.clip(40,1400) / Select.kr(index, ~winterSampleRoots) * BufRateScale.kr(buf) * ratio;
    var frames = BufFrames.kr(buf);
    var position = Phasor.ar(reset, rate, 0, frames, from + (frames * startFraction));
    var recorded = BufRd.ar(1, buf, position, 1, 4);
    var soft = LPF.ar(recorded, ((frequency*4)+650).clip(900,6000));
    // Above 1 the colour control extrapolates past the original recording.
    // Approximate dB per extra unit, from playing the A2, G3 and A4 loops
    // across their registers. Keep the same correction through a glide.
    var excess = (brightness - 1).max(0) * Select.kr(index, [3.6, 2.55, 2.0]);
    var trim = (excess.neg * \bowedLevelComp.ir(0).clip(0,1)).dbamp;
    if(phaseTap.notNil) { phaseTap.(position) };
    (soft + ((recorded-soft) * brightness)) * trim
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

~winterOutput = { |signal, heldMix=0|
    var alive = LagUD.kr(\transportAlive.kr(1), 0.15, 0.5);
    var unmuted = LagUD.kr(1 - \sensorMuted.kr(0), 0.15, 0.5);
    var level = LeakDC.ar(signal) * \outputTrim.kr(0.42) * alive * unmuted.max(heldMix);
    Out.ar(\out.kr(0), Limiter.ar(level, \rolePeakLimit.kr(0.7)))
};

~winterRoomMix = { |dry, wet|
    XFade2.ar(dry, wet, Lag.kr(\reverbMix.kr(0.4).clip(0,1), 0.03) * 2 - 1)
};

// Each performance node owns its deadline. TDelay ignores further requests
// until the first 15 seconds have elapsed, including already bundled events.
~winterChallenge = { |strike, gate|
    var request = \challenge.tr(0);
    var ready = (PulseCount.kr(strike) > 0) * gate;
    var valid = request * ready;
    var active = SetResetFF.kr(valid, TDelay.kr(valid, 15) + (gate <= 0)) * gate;
    var edge = HPZ1.kr(active);
    (request: request, ready: ready, active: active, start: edge > 0,
        resume: (edge < 0) * gate, blend: VarLag.kr(active, 0.16, warp: \sine),
        normal: 1 - VarLag.kr(Gate.kr(active, gate), 0.16, warp: \sine))
};

~winterStrongest = { |values|
    var best = values[0], index = 0;
    values.drop(1).do { |v,i|
        index = Select.kr(v > best, [index, i+1]);
        best = best.max(v);
    };
    index
};

~winterChallengeReply = { |state, frequency|
    var pitch = Latch.kr(frequency, state[\start]);
    var status = state[\ready] * (2 - state[\start]); // 0 waiting, 1 accepted, 2 already held
    var remaining = (15 - Sweep.kr(state[\start])).max(0) * state[\active];
    SendReply.kr(state[\request], '/winter/challenge', [\challengePort.kr(0), status, pitch, remaining]);
    Poll.kr(state[\start], pitch, "WINTER_HELD_HZ");
    Poll.kr(state[\resume], Timer.kr(state[\start] + state[\resume]), "WINTER_RESUME_AFTER_S");
};

// Rank a pressed key above a release, a release above a rest, then by strike order.
~winterNotePriority = { |count, hit, down, env|
    Latch.kr(count, hit) + ((count+1) * ((env > 0.001) + (2*down)))
};

// Layer A — 一个槽是一整个和弦。起音时锁定音高、音量和力度；换区时两槽同时淡入淡出。
~winterGround = { |name, blinkEnabled=false|
    SynthDef(name, {
        var gate = \gate.kr(1), bank = \voicingBank.kr(0);
        var freqs = ~winterFrequencies.(bank);
        var gains = Select.kr(bank, [\voiceWeightsA.kr([1,1,1,1,0,0]), \voiceWeightsB.kr([1,1,1,1,0,0])]);
        // Lower middle of the populated pitches (also handles unsorted chords).
        var occupied = gains > 0, middle = (occupied.sum - 1).max(0).div(2);
        var middleLane = freqs.collect { |f,i|
            ((((freqs < f) * occupied).sum - middle).abs < 0.5) * occupied[i] * i
        }.sum;
        var color = ~winterBrightness.();
        var cutoff = \cutoffHz.kr(1800) * color[1];
        var ratios = Array.fill(6, { |n| ~winterDrift.(n, \driftAmount.kr(1).clip(0,1)) });
        var pipe = \pipeMix.ir(0).clip(0,1), air = \pipeAir.ir(0).clip(0,1) * pipe;
        var partials = ~winterPipePartials.(~winterWeights.(color[0]) * ~winterBeating.(ratios), color[0], pipe);
        var knee = 500 + (480 * color[0]);
        // Saved takes with no pipe controls retain their original 2449 Hz breath.
        var wind = PinkNoise.ar;
        var breath = BPF.ar(wind, 2449, 1.02) * \breathLevel.kr(0.075).clip(0,0.15) * (1-pipe);
        var trigger = Changed.kr(bank).max(\chordTrigger.tr(0)) * \chordEnabled.kr(1) * gate;
        var morph = \voicingCrossfade.kr(1.3).max(0.008);
        var step = 0, lowest = 0, epoch, roomLevel = 1, count, current, attack, release;
        var voices, raw, lift, tape, room, signal, eq, challenge, selected, held, heldHz, resumeEpoch;
        if(blinkEnabled) {
            step = \driftStep.tr(0) * gate;
            lowest = \driftLowest.tr(0) * step;
            epoch = PulseCount.kr(step);
            trigger = trigger.max(step);
            roomLevel = Ramp.kr(1 - (0.7 * \driftFocus.kr(0)), 0.025);
        };
        challenge = ~winterChallenge.(trigger, gate);
        // Keep the sounding slot intact. On release read today's bank once.
        trigger = (trigger * (1 - challenge[\active] + challenge[\start])).max(challenge[\resume]);
        count = PulseCount.kr(trigger);
        current = (count-1) % 6;
        attack = Select.kr(count > 1, [\chordAttack.kr(2.5), morph]);
        release = Select.kr(gate > 0, [\chordRelease.kr(6), morph]);
        if(blinkEnabled) {
            attack = Select.kr(step, [attack, \driftAttack.kr(0.02)]);
            release = Select.kr(step, [release, \chordRelease.kr(6)]);
        };
        resumeEpoch = PulseCount.kr(challenge[\resume]);
        attack = Select.kr(challenge[\resume], [attack, 0.16]);
        voices = Array.fill(6, { |slot|
            var active = (current-slot).abs < 0.5, hit = trigger * active;
            var pitches = Latch.kr(freqs, hit), weights = Latch.kr(gains, hit);
            var strength = Latch.kr(\strikeStrength.kr(1).clip(0,1), hit);
            var gain = \chordSlotGain.kr(1).clip(0,1) * Select.kr(\normalizeChord.ir(0),
                [1, 2 / weights.squared.sum.max(1).sqrt]);
            var env = EnvGen.kr(Env.adsr(Latch.kr(attack, hit), 2, 0.9, release, curve: \sine),
                active * gate * (count > 0));
            var contour = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            // Open the air before the chord blooms. Neither the five rapid
            // blink steps nor a challenge return is a new breath.
            var inlet = EnvGen.kr(Env.perc(0.12, 0.76, curve: \sine), hit * (1-step) * (1-challenge[\resume]));
            var opening = env.max(0).sqrt;
            // Square root of the sine crossfade keeps uncorrelated chords
            // from losing power halfway through a change.
            var level = env + ((opening-env) * pipe);
            var airEnv = level + (1.35 * opening.sqrt * inlet);
            var windGain = strength * weights.abs.sum.clip(0,1);
            var handoff = 1, tone, panned, tones, lane = Latch.kr(middleLane, hit);
            var middleHz = Select.kr(lane, pitches);
            // A's channel chords have four to six notes in every playback mode.
            tones = Array.fill(6, { |n|
                // A high chord tone keeps its fundamental and contributes fewer bright upper partials.
                var rolloff = (1 + (((1..6)*pitches[n]/knee).squared)).reciprocal;
                ~winterTone.(pitches[n], partials * rolloff, ratios[n]) * weights[n]
            });
            tone = Mix(tones) * 0.5;
            tone = ~winterFilter.(tone, cutoff * (1 + (contour * 0.3)));
            tone = (tone + (breath * windGain * (0.3 + (0.7 * contour)))) * level;
            tone = tone + (~winterPipeWind.(wind, pitches[0], middleHz) * windGain * air * airEnv);
            if(blinkEnabled) { handoff = Ramp.kr((Latch.kr(epoch, hit)-epoch).abs < 0.5, 0.032) };
            handoff = handoff * ((Latch.kr(resumeEpoch, hit)-resumeEpoch).abs < 0.5);
            panned = Pan2.ar(tone * strength * gain * handoff, (slot%3-1)*0.25);
            [panned, panned * Latch.kr(lowest, hit), (env + (0.00001*active)) * strength * handoff,
                Pan2.ar(Select.ar(lane, tones) * 0.5 * strength * gain, (slot%3-1)*0.25),
                middleHz]
        });
        raw = Mix(voices.collect(_[0]));
        lift = Mix(voices.collect(_[1]));
        selected = Latch.kr(~winterStrongest.(voices.collect(_[2])), challenge[\start]);
        heldHz = Select.kr(selected, voices.collect(_[4]));
        ~winterChallengeReply.(challenge, heldHz);
        held = 2.collect { |ch| Select.ar(selected, voices.collect { |v| v[3][ch] }) };
        held = LPF.ar(~winterFilter.(held, cutoff) * 0.018, 3600) * 0.9;
        // 先轻推饱和，再压暗高频。饱和在输出衰减之前才会产生可听的泛音。
        tape = LPF.ar(((raw + (lift*0.07)) * 0.65).tanh / 0.65, 3600) * 0.018;
        room = ~winterRoom.(tape * challenge[\normal], [0.45,0.65], 2400, 3400,
            lift * 0.00324 * challenge[\normal], roomLevel);
        signal = ~winterRoomMix.(room[0], room[1]);
        signal = (signal * challenge[\normal]) + (held * challenge[\blend]);
        eq = BPeakEQ.ar(signal, 650, \chordEqRq.kr(1.2).clip(0.1,3), \chordEqDb.kr(-2.5).clip(-12,0));
        signal = Select.ar(\liminalMix.ir(0), [signal, eq]);
        ~winterOutput.(signal);
    })
};

// B 独享一个回声环。单声道发送先到左边，交叉反馈后到右边，再折回左边。
~winterMotiveRoom = { |dry, beat|
    var back = LocalIn.ar(2);
    var send = dry.sum * 0.55;
    var times = Lag.kr(beat.clip(0.16, 2), 0.3) * [0.375, 0.625];
    // Move the silent tap to the new tempo, then crossfade. A continuously
    // moving read head alone can turn a jaw movement into a large pitch sweep.
    var stable = \echoStability.ir(0).clip(0,1);
    var flip = ToggleFF.kr(Impulse.kr(5));
    var fade = VarLag.kr(flip, 0.14, warp: \sine);
    var input = [send + (back[1]*0.36), back[0]*0.78];
    var taps = [1-flip, flip].collect { |update|
        var locked = Latch.kr(times, update).max(0.06);
        DelayC.ar(input, 1.3, times + ((locked-times) * stable))
    };
    var echo = taps[0] + ((taps[1]-taps[0]) * fade);
    var direct, octave, wet;
    echo = LPF.ar(HPF.ar(echo, \delayHighpassHz.kr(240)), 4600);
    LocalOut.ar(echo);
    direct = dry + (echo * Lag.kr(\delayMix.kr(0.65).clip(0,1), 0.04) * 0.58);
    // 在混响入口混入高八度，保住干声的原音高。每层只计算一次移调和混响。
    send = direct.sum * 0.5;
    octave = PitchShift.ar(HPF.ar(send, 420), 0.18, 2, 0.006, 0.009);
    wet = GVerb.ar(send + (LPF.ar(octave, 6500) * \shimmerMix.kr(0.55).clip(0,1)),
        48, \reverbTime.kr(6).clip(0.2,30), 0.55, 0.5, 26, 0, 0.18, 0.72, 64);
    ~winterRoomMix.(direct, LPF.ar(HPF.ar(wet, \reverbHighpassHz.kr(260)), 6800))
};

// 触发器在起音前混合六种律动。noteRegion 是这个音实际采用的弹法。
// P4 有自己的八个长音槽，密集的阶梯音不会抢走仍在滑行的音。所有音共用原来的房间。
~winterMotives = { |name, blinkEnabled=false, source=\bowedVibraphone|
    SynthDef(name, {
        var gate = \gate.kr(1);
        var region = \noteRegion.kr(0).clip(0,5);
        var requestedHit = \noteTrigger.tr(0) * gate;
        var audibleHit = requestedHit * (1 - \sensorMuted.kr(0));
        var challenge = ~winterChallenge.(audibleHit, gate);
        // During the short entry fade only outgoing sound may reach the return.
        // Once fully faded, run the normal slots silently to the current beat.
        var entering = challenge[\active] * (challenge[\normal] > 0) * (1-challenge[\start]);
        var hit = requestedHit * (1-entering);
        var heard = audibleHit * (1-challenge[\active]+challenge[\start]);
        var serial = PulseCount.kr(hit);
        var phraseEpoch = \phraseEpoch.kr(0);
        var slots = 16, current = \noteSlot.kr(0);
        var color = ~winterBrightness.(), beat = \beatSeconds.kr(2/3);
        var evenness = \noteEvenness.ir(0);
        var stableAttack = evenness > 0;
        var alphaRange = \alphaBrightnessRange.ir(1);
        var attack = Select.kr(region, [0.012,0.006,0.007,0.048,0.003,0.55]);
        var release = Select.kr(region, [0.15,0.32,0.08,0.42,0.065,6.8]);
        var shade = (Select.kr(region, [1.1,1.8,0.43,0.88,2.0,0.92]) - 1) * (1-evenness) + 1;
        var gain = (Select.kr(region, [1.0,0.93,1.3,0.93,1.14,0.64]) - 1) * (1-evenness) + 1;
        var makeTone, neighbor, neighborPitch, neighborPhase = DC.ar(0), dip = 0, dipSlot = 0;
        var tremble = 0, duration, gestureHold = 0;
        var voices, selected, dry, room, sustained, blend = challenge[\blend], start = challenge[\start];
        var capture, sounding, pitch, sampleTarget, pan, level, filterScale, phase;
        var strength = (\noteStrength.kr(1) - 1) * (1-evenness) + 1;
        if(source == \bowedVibraphone) {
            makeTone = { |f, dest, tap, reset=0, from=0, startFraction=0|
                ~winterBowedVibraphoneTone.(f, dest, color[0]*alphaRange, 1, tap, reset, from, startFraction)
            };
        } {
            var partials = ~winterWeights.(color[0], \woodwind.ir(0));
            makeTone = { |f| ~winterTone.(f, partials, 1!6) };
        };
        if(blinkEnabled) {
            var fade;
            tremble = \trembleTrigger.tr(0) * gate * (1-challenge[\active]);
            duration = \trembleDuration.kr(0.12).max(0.008);
            fade = \trembleFade.kr(0.02).clip(0.002, duration*0.5);
            gestureHold = Trig1.kr(tremble, duration + \trembleReturn.kr(0.075));
            neighborPitch = Latch.kr(\trembleFrequency.kr(440), tremble);
            neighbor = makeTone.(neighborPitch, neighborPitch, { |pos| neighborPhase = pos }, tremble);
            dipSlot = Latch.kr(\trembleSlot.kr(0).clip(0,slots-1), tremble);
            dip = EnvGen.ar(Env([0,1,1,0], [fade,duration-(2*fade),fade], \sine), tremble);
        };
        voices = Array.fill(slots, { |slot|
            var strike = hit * ((current-slot).abs < 0.5);
            var lane = Latch.kr(region, strike);
            var belongs = (Latch.kr(phraseEpoch, strike)-phraseEpoch).abs < 0.5;
            // Fade the outgoing phrase and let the new note's envelope
            // shape its attack, including short notes on the boundary.
            var phraseGain = Select.kr(stableAttack, [Ramp.kr(belongs, 0.15),
                LagUD.kr(belongs, ControlDur.ir, 0.15)]);
            var target = Latch.kr(\noteFrequency.kr(440), strike).clip(40,1400);
            var origin = Latch.kr(\glideOrigin.kr(220), strike).clip(40,1400);
            var hold = Latch.kr(\noteHold.kr(0.12), strike).max(0.008);
            var ornament = if(blinkEnabled) { gestureHold * ((dipSlot-slot).abs < 0.5) } { 0 };
            var elapsed = Phasor.kr(strike, ControlDur.ir * (1-ornament), 0, 86400);
            var arc = (elapsed / (hold*0.82).max(0.08)).clip(0,1);
            var freq = Select.kr((lane-5).abs < 0.5, [target, origin * ((target/origin) ** arc)]);
            var keyDown = Trig1.kr(strike, hold).max(ornament) * gate;
            var env = EnvGen.kr(Env.asr(Latch.kr(attack, strike), 1, Latch.kr(release, strike), \sine), keyDown);
            var tone, panned, pos = DC.ar(0), dest = target, filterScale = Latch.kr(shade, strike);
            var pan = Latch.kr(\notePan.kr(0), strike);
            var level = Latch.kr(strength * gain, strike);
            pan = pan + SinOsc.kr(0.021 + (slot*0.0007), slot*1.7, 0.028);
            // A new bow starts in a steady part of the sample. A challenged
            // note continues from its current playback head.
            tone = makeTone.(freq, target, { |position| pos = position }, strike*stableAttack, 0, stableAttack*0.45);
            if(blinkEnabled) {
                var bend = dip * ((dipSlot-slot).abs < 0.5);
                var onNeighbor = A2K.kr(bend) > 0.5;
                // Crossfade within this voice, with a soft articulation at both pitch changes.
                tone = (tone + ((neighbor-tone) * bend)) * (1 - (1.4*bend*(1-bend)));
                freq = Select.kr(onNeighbor, [freq, neighborPitch]);
                dest = Select.kr(onNeighbor, [target, neighborPitch]);
                pos = Select.ar(onNeighbor, [pos, neighborPhase]);
            };
            tone = ~winterFilter.(tone, \cutoffHz.kr(3200) * color[1] * filterScale);
            panned = Pan2.ar(tone * level * 0.008, pan);
            (dry: panned * env * phraseGain, rank: ~winterNotePriority.(serial, strike, keyDown * belongs, env * belongs),
                sounding: (keyDown + (env > 0.001)).clip(0,1) * belongs, freq: freq, dest: dest,
                phase: pos, pan: pan, level: level, shade: filterScale)
        });
        selected = ~winterStrongest.(voices.collect(_[\rank]));
        sounding = Select.kr(selected, voices.collect(_[\sounding])) * (1 - \sensorMuted.kr(0));
        capture = { |key, last|
            Latch.kr(Select.kr(sounding, [Latch.kr(last, heard), Select.kr(selected, voices.collect(_[key]))]), start)
        };
        pitch = capture.(\freq, \noteFrequency.kr(440));
        sampleTarget = capture.(\dest, \noteFrequency.kr(440));
        pan = capture.(\pan, \notePan.kr(0));
        level = capture.(\level, strength * gain);
        filterScale = capture.(\shade, shade);
        // Continue from the selected sample's read head. The normal slot can
        // now be reused without moving or re-attacking the sustained note.
        phase = Select.ar(selected, voices.collect(_[\phase]));
        sustained = makeTone.(pitch, sampleTarget, nil, start, phase);
        sustained = ~winterFilter.(sustained, \cutoffHz.kr(3200) * color[1] * filterScale);
        sustained = Pan2.ar(sustained * level * 0.008, pan);
        ~winterChallengeReply.(challenge, pitch);
        dry = Mix(voices.collect(_[\dry]));
        room = ~winterMotiveRoom.(dry * challenge[\normal], beat);
        ~winterOutput.((room * challenge[\normal]) + (sustained * blend * 0.85), blend);
    })
};

// 角色在构建时选择。旧录制的构建入口保存在 old/performance_winter.scd。
~winterField = { |name, role, blinkEnabled=false, source=\bowedVibraphone|
    switch(role,
        \A, { ~winterGround.(name, blinkEnabled) },
        \B, { ~winterMotives.(name, blinkEnabled, source) },
        { Error("Unknown Winter role: " ++ role).throw })
};
