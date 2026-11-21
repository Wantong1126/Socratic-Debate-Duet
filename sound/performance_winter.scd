~winterDriftBus = 16;
~winterPartials = Array.fill(6, { |index| (index+1) ** -1.65 });

~winterTone = { |frequency, partials|
    var f = frequency.clip(40,1400);
    Mix(Array.fill(6, { |i|
        var partial = f*(i+1);
        SinOsc.ar(partial.min(20000), 0, partials[i] * (partial < 20000))
    }))
};

~winterFilter = { |tone, contour, cutoff, resonance, cutoffGain|
    RLPF.ar(tone, (cutoff.clip(500,7500) * (1 + (contour*0.3)) * cutoffGain).clip(500,7500),
        resonance.clip(0.7,2).reciprocal)
};

// Persistent role synths: immutable pitch per overlapping envelope, shared FX.
~winterField = { |name, role, blinkEnabled=false|
    var isB = role == \B, capacity = if(role == \B) { 36 } { 6 };
    SynthDef(name, { |out=0, gate=1, transportAlive=1, outputTrim=0.42,
        reverbMix=0.4, reverbTime=9, noteAttack=0.8, noteRelease=5,
        cutoffHz=1800, resonanceQ=1.1, chordAttack=2.5, chordRelease=6,
        associationBrightness=0|
        var bank, frequencies, trigger, counter, voices, dry, feedback, echo, wet, signal;
        var groups, shade, alive, brightness, basePartials, brightPartials, partialWeights, cutoffGain;
        var chordHold, weights, tremble, neighborFrequency, trembleDuration, trembleFade;
        bank = NamedControl.kr(\voicingBank, 0);
        frequencies = Select.kr(bank, [
            NamedControl.kr(\voiceFrequenciesA, 65.41!6),
            NamedControl.kr(\voiceFrequenciesB, 65.41!6)
        ]);
        chordHold = if(blinkEnabled and: { isB.not }) { NamedControl.kr(\chordHold, 1) } { 1 };
        weights = if(blinkEnabled and: { isB.not }) {
            Select.kr(bank, [NamedControl.kr(\voiceWeightsA, [1,1,1,1,0,0]),
                NamedControl.kr(\voiceWeightsB, [1,1,1,1,0,0])])
        } { 1!6 };
        if(blinkEnabled and: { isB }) {
            tremble = NamedControl.tr(\trembleTrigger, 0);
            neighborFrequency = NamedControl.kr(\trembleFrequency, 440);
            trembleDuration = NamedControl.kr(\trembleDuration, 0.12);
            trembleFade = NamedControl.kr(\trembleFade, 0.02);
        };
        groups = Lag.kr(NamedControl.kr(\musicGroups, [1,1,1,1]), 0.35);
        shade = (groups[1] / groups[0].max(0.18)).clip(1, 5.6);
        brightness = ((shade-1) / ((1/0.18)-1)).clip(0,1) * associationBrightness;
        basePartials = ~winterPartials;
        brightPartials = [0.65, 0.56, 0.42, 0.30, 0.25, 0.19];
        partialWeights = basePartials.collect({ |base, index| base + ((brightPartials[index]-base) * brightness) });
        partialWeights = partialWeights * (basePartials.squared.sum / partialWeights.squared.sum).sqrt;
        cutoffGain = Select.kr(associationBrightness, [shade.sqrt, 1]);
        trigger = if(isB) { NamedControl.tr(\noteTrigger, 0) } {
            Changed.kr(bank) + Impulse.kr(0)
        } * gate;
        counter = (PulseCount.kr(trigger)-1) % capacity;
        voices = Array.fill(capacity, { |slot|
            var hit, pitches, env, filterEnv, tone, holdGate, gains, count;
            hit = trigger * ((counter-slot).abs < 0.5);
            pitches = Latch.kr(frequencies, hit);
            holdGate = if(isB) { Trig1.kr(hit, 1.6) } { ((counter-slot).abs < 0.5) * gate * chordHold };
            env = EnvGen.kr(Env.adsr(
                if(isB) { noteAttack } { chordAttack },
                if(isB) { 1 } { 2 },
                if(isB) { 0.85 } { 0.9 },
                if(isB) { noteRelease } { chordRelease }, curve: \sine), holdGate);
            filterEnv = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            count = if(isB) { 1 } { if(blinkEnabled) { 6 } { 4 } };
            gains = if(blinkEnabled and: { isB.not }) { Latch.kr(weights, hit) } { weights };
            tone = Mix(Array.fill(count, { |n|
                ~winterTone.value(pitches[n], partialWeights) * gains[n] / if(isB) { 1 } { 2 }
            }));
            if(blinkEnabled and: { isB }) {
                // Crossfade only the slot that holds the newest note at the blink.
                var event = tremble * ((counter-slot).abs < 0.5) * gate;
                var neighbor = ~winterTone.value(Latch.kr(neighborFrequency, event), partialWeights);
                var mix = EnvGen.ar(Env([0,1,1,0], [trembleFade, trembleDuration-(2*trembleFade), trembleFade], \lin), event);
                tone = (tone * (1-mix)) + (neighbor * mix);
            };
            tone = ~winterFilter.value(tone, filterEnv, cutoffHz, resonanceQ, cutoffGain);
            Pan2.ar(tone * env, if(isB) { 0.08 } { (slot%3-1)*0.25 })
        });
        dry = Mix(voices) * if(isB) { 0.009 } { 0.018 };
        if(blinkEnabled and: { isB.not }) { dry = dry + In.ar(~winterDriftBus, 2) };
        feedback = LocalIn.ar(2);
        echo = DelayC.ar(dry + (feedback * 0.35), 0.7, [0.45,0.65]);
        echo = LPF.ar(HPF.ar(echo, 180), 2600);
        LocalOut.ar(echo);
        dry = dry + (echo * 0.32);
        wet = GVerb.ar(dry.sum*0.5, 60, reverbTime, 0.65, 0.5,
            30, 0, 0.12, 0.65, 80);
        wet = LPF.ar(HPF.ar(wet, 150), 3500);
        signal = XFade2.ar(dry, wet, reverbMix*2-1);
        alive = LagUD.kr(transportAlive, 0.15, 0.5);
        Out.ar(out, Limiter.ar(LeakDC.ar(signal) * outputTrim * alive, 0.7));
    });
};

// Every drift step owns immutable frequencies and a full release on A's FX bus.
~winterDriftChord = {
    SynthDef(\performanceDriftChord, { |gate=1, attack=0.02, release=6, cutoffHz=1800, resonanceQ=1.1|
        var frequencies = NamedControl.kr(\frequencies, 65.41!6);
        var weights = NamedControl.kr(\weights, 0!6);
        var groups = Lag.kr(NamedControl.kr(\musicGroups, [1,1,1,1]), 0.35);
        var shade = (groups[1] / groups[0].max(0.18)).clip(1,5.6);
        var contour = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine));
        var envelope = EnvGen.kr(Env.adsr(attack, 2, 0.9, release, curve: \sine), gate, doneAction: Done.freeSelf);
        var tone = Mix(frequencies.collect { |f,i| ~winterTone.value(f, ~winterPartials) * weights[i] / 2 });
        tone = ~winterFilter.value(tone, contour, cutoffHz, resonanceQ, shade.sqrt);
        Out.ar(~winterDriftBus, Pan2.ar(tone * envelope * 0.018));
    });
};
