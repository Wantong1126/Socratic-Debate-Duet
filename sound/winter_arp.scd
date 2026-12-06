// 每个 B 建一个时钟。每次 tick 输入演奏秒数、每秒拍数、目标脑区和 A 正在用的 MIDI 和弦。
// 返回 nil 表示休止，返回参数数组时用 b.set(*args) 起音。用固定种子可以重演同一组输入。
~winterArpClock = { |seed=8, morphSeconds=16, lowHz=40, highHz=1400|
    var state = (1 + (seed % 2147483646)).asFloat;
    var draw = { state = (state * 16807) % 2147483647; state / 2147483647 };
    var phases = Array.fill(6, { Array.fill(4, { draw.() * 2pi }) });
    var due = 0.0 ! 6, steps = 0 ! 6, origins = Array.newClear(6), slots = [-1,-1];
    var lastTime, lastRate, beat = 0.0, target, changed = 0.0, from = 0.0 ! 6;
    var density = [1,0.40,1,1,0.42,1], holds = [0.74,0.14,0.48,0.86,0.18,0.95];
    var registers = [[65,84],[74,90],[45,62],[62,81],[76,90],[51,85]];
    var cachedChord, pools;
    var weightAt = { |at|
        var t = ((at-changed) / morphSeconds.max(1)).clip(0,1);
        var mix = t*t*(3-(2*t));
        from.collect { |w,i| w + (((i == target).asInteger-w)*mix) }
    };
    // 四条平滑噪声曲线各自连接相隔约 10–21 秒的随机值。只在起音时取样。
    var drift = { |lane, axis, at|
        var phase = phases[lane][axis];
        var pos = at*(0.047 + (0.013*axis) + (0.003*lane)) + phase;
        var index = pos.floor, t = pos-index, mix = t*t*(3-(2*t));
        var knot = { |i|
            var x = sin(((i+1)*127.1) + (phase*93.7)) * 43758.5453;
            (2*(x-x.floor))-1
        };
        ((1-mix)*knot.(index)) + (mix*knot.(index+1))
    };
    { |at, rate, motiveRegion, chord|
        var weights, hits = List.new, ticket, chosen, args;
        beat = beat + ((at-(lastTime ? at)) * ((lastRate ? rate)+rate) * 0.5);
        lastTime = at; lastRate = rate;
        if(target != motiveRegion) {
            from = if(target.isNil) { Array.fill(6, { |i| (i == motiveRegion).asInteger }) } { weightAt.(at) };
            target = motiveRegion; changed = at;
        };
        if(chord != cachedChord) {
            var classes = chord % 12;
            var legal = (0..127).select { |n|
                classes.includes(n%12) and: { n.midicps.inclusivelyBetween(lowHz, highHz.min(1400)) }
            };
            pools = registers.collect { |bounds|
                var notes = legal.select { |n| n.inclusivelyBetween(*bounds) };
                if(notes.isEmpty, legal, notes)
            };
            cachedChord = chord.copy;
        };
        weights = weightAt.(at);
        6.do { |lane|
            var step = steps[lane], period;
            if((beat+1e-9) >= due[lane]) {
                steps[lane] = step+1;
                period = [0.25,0.5,0.25,if(step.even, 2/3, 1/3),0.25,6][lane];
                period = period * (1 + (0.026*drift.(lane,0,at)));
                due[lane] = due[lane]+period;
                if(due[lane] <= beat) { due[lane] = beat+period };
                if((weights[lane] > 0) and: { (step == 0) or: { draw.() < (weights[lane]*density[lane]) } }) {
                    hits.add([lane,step,period])
                };
            };
        };
        if(hits.notEmpty) {
            var lane, step, period, pool, span, size, index, pitch, origin, pan, hold, accent, bank;
            ticket = draw.() * hits.sum { |h| weights[h[0]] };
            chosen = hits.detect { |h| ticket = ticket-weights[h[0]]; ticket <= 0 } ?? { hits.last };
            #lane, step, period = chosen;
            pool = pools[lane];
            if(pool.notEmpty) {
                span = (drift.(lane,1,at)+1)*0.5;
                size = (pool.size * (0.72+(0.28*span)) + 0.5).floor.asInteger.max(1);
                origin = origins[lane];
                index = switch(lane,
                    0, { (0..(size-1)).detect { |i| origin.isNil or: { pool[i] > origin } } ? 0 },
                    2, { if((step%4) == 3, (1+step.div(4)) % size, 0) },
                    3, { (step.div(2) + ((1+(2*span).asInteger)*(step%2))) % size },
                    5, { if(origin.isNil or: { origin < ((pool[0]+pool[size-1])*0.5) }, size-1, 0) },
                    { (draw.()*size).floor.asInteger }
                );
                pitch = pool[index]; origins[lane] = pitch;
                if(pool.includes(origin).not) { origin = pool[0] };
                pan = [-0.24,0.35,-0.08,if(step.even,0.3,-0.3),0.76,if(step.even,0.3,-0.3)][lane];
                if((lane == 4) and: { draw.() < 0.5 }) { pan = pan.neg };
                pan = pan + (0.16*drift.(lane,2,at));
                hold = period/rate * holds[lane] * (1+(0.12*drift.(lane,3,at)));
                accent = if((step%4) == 0, 1, [0.8,0.76,0.65,0.8,0.77,0.85][lane]);
                bank = (lane == 5).asInteger;
                slots[bank] = (slots[bank]+1)%8;
                args = [\noteRegion,lane, \noteSlot,(8*bank)+slots[bank], \noteFrequency,pitch.midicps,
                    \glideOrigin,origin.midicps, \notePan,pan, \noteStrength,accent*weights[lane].sqrt,
                    \beatSeconds,rate.reciprocal, \noteHold,hold, \noteTrigger,1];
            };
        };
        args
    }
};
