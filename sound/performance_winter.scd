// The drift chords feed A's existing effects from a private stereo bus.
~winterDriftBus = 16;
~winterBasePartials = Array.fill(6, { |index| (index+1) ** -1.65 });

~winterTone = { |pitches, weights, scale, partials|
    Mix(pitches.collect { |f, n|
        f = f.clip(40,1400);
        Mix(Array.fill(6, { |i|
            var h = i+1, partial = f*h;
            SinOsc.ar(partial.min(20000), 0, partials[i] * (partial < 20000))
        })) * weights[n] / scale
    })
};

~winterShade = { |groups| (groups[1] / groups[0].max(0.18)).clip(1, 5.6) };

~winterFilter = { |tone, filterEnv, cutoffHz, resonanceQ, cutoffGain|
    RLPF.ar(tone, (cutoffHz.clip(500,7500)
        * (1 + (filterEnv*0.3)) * cutoffGain).clip(500,7500), resonanceQ.clip(0.7,2).reciprocal)
};

// Persistent role synths: immutable pitch per overlapping envelope, shared FX.
~winterField = { |name, role|
    var isB = role == \B, capacity = if(role == \B) { 36 } { 6 };
    SynthDef(name, { |out=0, gate=1, transportAlive=1, outputTrim=0.42,
        reverbMix=0.4, reverbTime=9, noteAttack=0.8, noteRelease=5,
        cutoffHz=1800, resonanceQ=1.1, chordAttack=2.5, chordRelease=6,
        associationBrightness=0, chordHold=1|
        var bank, frequencies, trigger, counter, voices, dry, feedback, echo, wet, signal;
        var groups, shade, alive, brightness, basePartials, brightPartials, partialWeights, cutoffGain;
        bank = NamedControl.kr(\voicingBank, 0);
        frequencies = Select.kr(bank, [
            NamedControl.kr(\voiceFrequenciesA, 65.41!6),
            NamedControl.kr(\voiceFrequenciesB, 65.41!6)
        ]);
        groups = Lag.kr(NamedControl.kr(\musicGroups, [1,1,1,1]), 0.35);
        shade = ~winterShade.value(groups);
        brightness = ((shade-1) / ((1/0.18)-1)).clip(0,1) * associationBrightness;
        basePartials = ~winterBasePartials;
        brightPartials = [0.65, 0.56, 0.42, 0.30, 0.25, 0.19];
        partialWeights = basePartials.collect({ |base, index| base + ((brightPartials[index]-base) * brightness) });
        partialWeights = partialWeights * (basePartials.squared.sum / partialWeights.squared.sum).sqrt;
        cutoffGain = Select.kr(associationBrightness, [shade.sqrt, 1]);
        trigger = if(isB) { NamedControl.tr(\noteTrigger, 0) } {
            Changed.kr(bank) + Impulse.kr(0)
        } * gate;
        counter = (PulseCount.kr(trigger)-1) % capacity;
        voices = Array.fill(capacity, { |slot|
            var hit, pitches, env, filterEnv, tone, holdGate, count;
            hit = trigger * ((counter-slot).abs < 0.5);
            pitches = Latch.kr(frequencies, hit);
            holdGate = if(isB) { Trig1.kr(hit, 1.6) } { ((counter-slot).abs < 0.5) * gate * chordHold };
            env = EnvGen.kr(Env.adsr(
                if(isB) { noteAttack } { chordAttack },
                if(isB) { 1 } { 2 },
                if(isB) { 0.85 } { 0.9 },
                if(isB) { noteRelease } { chordRelease }, curve: \sine), holdGate);
            filterEnv = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            count = if(isB) { 1 } { 4 };
            tone = ~winterTone.value(pitches.keep(count), 1!count, if(isB) { 1 } { 2 }, partialWeights);
            tone = ~winterFilter.value(tone, filterEnv, cutoffHz, resonanceQ, cutoffGain);
            Pan2.ar(tone * env, if(isB) { 0.08 } { (slot%3-1)*0.25 })
        });
        dry = Mix(voices) * if(isB) { 0.009 } { 0.018 };
        if(isB.not) { dry = dry + In.ar(~winterDriftBus, 2) };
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

~winterDrift = {
    SynthDef(\performanceDrift, { |gate=1, attack=0.04, release=6, level=0.55, cutoffHz=1800, resonanceQ=1.1|
        var pitches, weights, groups, filterEnv, tone, envelope;
        pitches = NamedControl.kr(\frequencies, 65.41!6);
        weights = NamedControl.kr(\weights, 0!6);
        groups = Lag.kr(NamedControl.kr(\musicGroups, [1,1,1,1]), 0.35);
        filterEnv = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine));
        tone = ~winterTone.value(pitches, weights, 2, ~winterBasePartials);
        tone = ~winterFilter.value(tone, filterEnv, cutoffHz, resonanceQ, ~winterShade.value(groups).sqrt);
        envelope = EnvGen.kr(Env.adsr(attack, 2, 0.9, release, curve: \sine), gate, doneAction: Done.freeSelf);
        Out.ar(~winterDriftBus, Pan2.ar(tone * envelope * level * 0.018));
    });
};
