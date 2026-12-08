// Christmas (Wardrobe.swift says when it is worn): Tako dressed for Christmas, not a second body. Like every outfit it
// changes only what an outfit may (Outfit.swift): a velvet hat whose floppy tip, pompom and little bell swing and bounce
// with the goo; a knitted scarf whose loose ends lag behind it; rosy cheeks in the cold; and things that come and go with
// what Tako is doing.
// The highlight is a string of fairy lights, nestled in the hat's fur and wound round the strands it holds a window by.
// Left alone they twinkle; while it works they chase out along the strands to the window it is working on; when a job is
// done they flash together and the pompom throws out a puff of stars and snow. Stuck on a job, a bulb or two flickers.
// Asleep, snow falls round it and settles on its hat; it shakes it off when it wakes.
// The twinkle, the falling snow and the snow settling are Core Animation's, so a resting Tako spends no frames on them.
// Quiet (presenting or sharing the screen) the lights stand still and nothing is thrown into the air.
import AppKit
import QuartzCore

final class Yule {
    // over the goo and under the face: the scarf, then the hat
    let scarfBack = CAShapeLayer(), scarf = CAShapeLayer(), scarfShade = CAShapeLayer(), scarfRib = CAShapeLayer()
    let scarfStripe = CAShapeLayer(), fringe = CAShapeLayer()
    let hat = CAGradientLayer(), hatMask = CAShapeLayer(), hatShade = CAShapeLayer(), hatCrease = CAShapeLayer()
    let hatSheen = CAShapeLayer(), hatEdge = CAShapeLayer()
    let brim = CAShapeLayer(), brimShade = CAShapeLayer(), brimFur = CAShapeLayer(), pom = CAShapeLayer(), pomShade = CAShapeLayer()
    let snowCap = CAShapeLayer(), bell = CAShapeLayer(), bellMark = CAShapeLayer(), bellShine = CAShapeLayer(), cheeks = CAShapeLayer()
    // in front of everything: the string of lights, and what goes into the air
    let wire = CAShapeLayer()
    let bulbs: [CAShapeLayer] = (0..<20).map { _ in CAShapeLayer() }
    let snow = CAEmitterLayer(), burst = CAEmitterLayer()
    var shapes: [CAShapeLayer] {
        [scarfBack, scarf, scarfShade, scarfRib, scarfStripe, fringe, hatMask, hatShade, hatCrease, hatSheen, hatEdge,
         brim, brimShade, brimFur, pom, pomShade, snowCap, bell, bellMark, bellShine, cheeks, wire]
    }

    // the loose parts: how far the hat's tip swings and flops, the bell, the scarf's ends
    var swing: CGFloat = 0, swingV: CGFloat = 0, bend: CGFloat = 0.86, bendV: CGFloat = 0
    var bellA: CGFloat = 0, bellV: CGFloat = 0, tail: CGFloat = 0, tailV: CGFloat = 0
    var lastV = V(), wasHappy = false, flashAt = -10.0, burstAt = -10.0, shakeAt = -10.0, pettedSeen = false
    var asleep = false
    var lightMode = "", bulbsFor: CGFloat = 0, cellsFor: CGFloat = 0, used = 0
    var pomAt: V?   // where the pompom is, for the puff of stars

    static let palette: [NSColor] = [
        NSColor(srgbRed: 1, green: 0.3, blue: 0.28, alpha: 1), NSColor(srgbRed: 1, green: 0.8, blue: 0.24, alpha: 1),
        NSColor(srgbRed: 0.27, green: 0.88, blue: 0.47, alpha: 1), NSColor(srgbRed: 0.38, green: 0.67, blue: 1, alpha: 1),
    ]
    static let green = NSColor(srgbRed: 0.1, green: 0.47, blue: 0.29, alpha: 1)
    static let cream = NSColor(srgbRed: 1, green: 0.97, blue: 0.91, alpha: 1)
    static let gold = NSColor(srgbRed: 1, green: 0.77, blue: 0.2, alpha: 1)

    func attach(_ root: CALayer, above: CALayer) {
        // bottom to top, each put directly above the goo's outline: the last one in ends up lowest
        let under: [CALayer] = [scarfBack, scarf, scarfShade, scarfRib, scarfStripe, fringe, hat, hatShade, hatCrease, hatSheen, hatEdge,
                                brim, brimShade, brimFur, pom, pomShade, bell, bellMark, bellShine, snowCap, cheeks]
        for layer in under.reversed() { root.insertSublayer(layer, above: above) }
        hat.mask = hatMask
        root.addSublayer(wire)
        for bulb in bulbs { root.addSublayer(bulb) }
        root.addSublayer(snow)
        root.addSublayer(burst)
        paint()
    }

    func paint() {
        let ink = NSColor(srgbRed: 0.055, green: 0.055, blue: 0.06, alpha: 1)
        scarfBack.fillColor = Yule.green.blended(withFraction: 0.35, of: ink)?.cgColor
        scarf.fillColor = Yule.green.cgColor
        scarfShade.fillColor = NSColor(srgbRed: 0.02, green: 0.16, blue: 0.08, alpha: 0.45).cgColor
        scarfRib.fillColor = NSColor(srgbRed: 0.03, green: 0.25, blue: 0.13, alpha: 0.55).cgColor
        scarfStripe.fillColor = Yule.cream.cgColor
        fringe.fillColor = nil
        fringe.strokeColor = Yule.cream.cgColor
        fringe.lineCap = .round
        // red velvet lit from above: bright on the crown, deep where it hangs down
        hat.colors = [NSColor(srgbRed: 0.93, green: 0.25, blue: 0.27, alpha: 1).cgColor, NSColor(srgbRed: 0.8, green: 0.09, blue: 0.13, alpha: 1).cgColor,
                      NSColor(srgbRed: 0.6, green: 0.05, blue: 0.09, alpha: 1).cgColor]
        hat.locations = [0, 0.55, 1]
        hat.startPoint = CGPoint(x: 0.4, y: 1)
        hat.endPoint = CGPoint(x: 0.6, y: 0)
        hatShade.fillColor = NSColor(srgbRed: 0.35, green: 0, blue: 0.03, alpha: 0.3).cgColor
        hatCrease.fillColor = NSColor(srgbRed: 0.3, green: 0, blue: 0.03, alpha: 0.42).cgColor
        hatSheen.fillColor = NSColor(srgbRed: 1, green: 0.75, blue: 0.75, alpha: 0.28).cgColor
        hatEdge.fillColor = nil
        hatEdge.strokeColor = NSColor(srgbRed: 0.42, green: 0.02, blue: 0.06, alpha: 1).cgColor
        hatEdge.lineJoin = .round
        // plush white fur, a little blue in its shadows
        for layer in [brim, pom] { layer.fillColor = Yule.cream.cgColor }
        for layer in [brimShade, pomShade] { layer.fillColor = NSColor(srgbRed: 0.78, green: 0.8, blue: 0.88, alpha: 0.85).cgColor }
        brimFur.fillColor = nil
        brimFur.strokeColor = NSColor(srgbRed: 0.72, green: 0.74, blue: 0.82, alpha: 0.7).cgColor
        brimFur.lineCap = .round
        snowCap.fillColor = NSColor(srgbRed: 0.99, green: 1, blue: 1, alpha: 1).cgColor
        snowCap.shadowColor = NSColor(srgbRed: 0.55, green: 0.65, blue: 0.85, alpha: 1).cgColor
        snowCap.shadowOpacity = 0.6
        snowCap.shadowOffset = .zero
        snowCap.opacity = 0
        bell.fillColor = Yule.gold.cgColor
        bell.strokeColor = NSColor(srgbRed: 0.58, green: 0.36, blue: 0.04, alpha: 1).cgColor
        bell.lineJoin = .round
        bellMark.fillColor = NSColor(srgbRed: 0.45, green: 0.26, blue: 0.02, alpha: 1).cgColor
        bellShine.fillColor = NSColor(white: 1, alpha: 0.85).cgColor
        cheeks.fillColor = NSColor(srgbRed: 1, green: 0.45, blue: 0.5, alpha: 0.7).cgColor
        cheeks.shadowColor = NSColor(srgbRed: 1, green: 0.4, blue: 0.48, alpha: 1).cgColor
        cheeks.shadowOpacity = 0.9
        cheeks.shadowOffset = .zero
        wire.fillColor = nil
        wire.strokeColor = NSColor(srgbRed: 0.16, green: 0.5, blue: 0.28, alpha: 1).cgColor
        wire.lineCap = .round
        wire.lineJoin = .round
        for (i, bulb) in bulbs.enumerated() {
            let color = Yule.palette[i % Yule.palette.count]
            bulb.fillColor = color.cgColor
            bulb.shadowColor = color.cgColor
            bulb.shadowOffset = .zero
            bulb.shadowOpacity = 0.95
            bulb.isHidden = true
            let cap = CAShapeLayer(), shine = CAShapeLayer()
            cap.fillColor = NSColor(srgbRed: 0.1, green: 0.32, blue: 0.18, alpha: 1).cgColor
            shine.fillColor = NSColor(white: 1, alpha: 0.75).cgColor
            bulb.addSublayer(shine)
            bulb.addSublayer(cap)
        }
        for emitter in [snow, burst] {
            emitter.birthRate = 0
            emitter.renderMode = .unordered
            // a soft blue-grey edge, so white snow still shows on a white window
            emitter.shadowColor = NSColor(srgbRed: 0.2, green: 0.3, blue: 0.5, alpha: 1).cgColor
            emitter.shadowOpacity = 0.45
            emitter.shadowRadius = 1.2
            emitter.shadowOffset = .zero
        }
        snow.emitterShape = .line
        burst.emitterShape = .point
    }

    func clear() {
        for layer in shapes { layer.path = nil }
        for bulb in bulbs { bulb.isHidden = true; bulb.removeAllAnimations() }
        hat.isHidden = true
        snowCap.removeAllAnimations()
        snowCap.opacity = 0
        snow.birthRate = 0
        burst.birthRate = 0
        lightMode = ""
        asleep = false
    }

    /// Anything of its own still moving by the frame: a spring settling, the puff of stars in the air, the shake.
    func busy(_ clock: Double) -> Bool {
        clock - burstAt < 1.4 || clock - shakeAt < 0.8 || clock - flashAt < 1.6
            || abs(swingV) > 0.02 || abs(bendV) > 0.02 || abs(bellV) > 0.03 || abs(tailV) > 0.02
    }

    // MARK: pictures for what goes into the air

    static func picture(_ side: Int, _ draw: (CGContext, CGFloat) -> Void) -> CGImage? {
        guard let context = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        draw(context, CGFloat(side))
        return context.makeImage()
    }
    /// A six-armed snowflake with little branches, white.
    static let flake: CGImage? = picture(48) { g, s in
        g.translateBy(x: s / 2, y: s / 2)
        g.setStrokeColor(NSColor.white.cgColor)
        g.setLineCap(.round)
        g.setLineWidth(s * 0.075)
        for k in 0..<6 {
            g.saveGState()
            g.rotate(by: CGFloat(k) * .pi / 3)
            g.move(to: .zero); g.addLine(to: CGPoint(x: 0, y: s * 0.44))
            for (at, length) in [(0.22, 0.12), (0.33, 0.08)] as [(CGFloat, CGFloat)] {
                g.move(to: CGPoint(x: 0, y: s * at)); g.addLine(to: CGPoint(x: -s * length, y: s * (at + length)))
                g.move(to: CGPoint(x: 0, y: s * at)); g.addLine(to: CGPoint(x: s * length, y: s * (at + length)))
            }
            g.strokePath()
            g.restoreGState()
        }
        g.setFillColor(NSColor.white.cgColor)
        g.fillEllipse(in: CGRect(x: -s * 0.08, y: -s * 0.08, width: s * 0.16, height: s * 0.16))
    }
    /// A soft round flake, for the snow that falls.
    static let soft: CGImage? = picture(32) { g, s in
        let colors = [NSColor(white: 1, alpha: 1).cgColor, NSColor(white: 1, alpha: 0.85).cgColor, NSColor(white: 1, alpha: 0).cgColor] as CFArray
        let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: colors, locations: [0, 0.45, 1])!
        g.drawRadialGradient(gradient, startCenter: CGPoint(x: s / 2, y: s / 2), startRadius: 0, endCenter: CGPoint(x: s / 2, y: s / 2), endRadius: s / 2, options: [])
    }
    /// A plump five-pointed star, white (tinted by the cell).
    static let star: CGImage? = picture(48) { g, s in
        let p = CGMutablePath()
        for k in 0..<10 {
            let a = CGFloat(k) * .pi / 5 + .pi / 2, d = (k % 2 == 0 ? 0.47 : 0.21) * s
            let q = CGPoint(x: s / 2 + cos(a) * d, y: s / 2 + sin(a) * d)
            if k == 0 { p.move(to: q) } else { p.addLine(to: q) }
        }
        p.closeSubpath()
        g.addPath(p)
        g.setFillColor(NSColor.white.cgColor)
        g.setStrokeColor(NSColor.white.cgColor)
        g.setLineWidth(s * 0.06)
        g.setLineJoin(.round)
        g.drawPath(using: .fillStroke)
    }

    /// The emitters' cells, sized to the goo.
    func cells(_ r: CGFloat) {
        guard abs(cellsFor - r) > 0.5 else { return }
        cellsFor = r
        func cell(_ name: String, _ image: CGImage?, width: CGFloat, color: NSColor) -> CAEmitterCell {
            let cell = CAEmitterCell()
            cell.name = name
            cell.contents = image
            cell.contentsScale = 2
            cell.scale = width / CGFloat((image?.width ?? 32) / 2)
            cell.scaleRange = cell.scale * 0.3
            cell.color = color.cgColor
            return cell
        }
        // the snow that falls while it sleeps: soft flakes and a few real ones, drifting down past it
        let fall = cell("soft", Yule.soft, width: r * 0.16, color: NSColor(white: 1, alpha: 0.95))
        let crystal = cell("crystal", Yule.flake, width: r * 0.26, color: NSColor(white: 1, alpha: 0.95))
        for (c, rate) in [(fall, Float(2.6)), (crystal, Float(0.9))] {
            c.birthRate = rate
            c.lifetime = 3.6
            c.velocity = r * 0.95
            c.velocityRange = r * 0.3
            c.emissionLongitude = -.pi / 2
            c.emissionRange = 0.35
            c.xAcceleration = r * 0.08
            c.spin = 0.5
            c.spinRange = 1.4
            c.alphaSpeed = -0.2
        }
        snow.emitterCells = [fall, crystal]
        // the puff out of the pompom: gold and white stars, real flakes, and bits of red and green
        var puff: [CAEmitterCell] = []
        for (name, image, width, color) in [("gold", Yule.star, r * 0.3, Yule.gold), ("white", Yule.star, r * 0.22, NSColor.white),
                                            ("flake", Yule.flake, r * 0.3, NSColor.white), ("red", Yule.soft, r * 0.16, Yule.palette[0]),
                                            ("green", Yule.soft, r * 0.16, Yule.palette[2])] as [(String, CGImage?, CGFloat, NSColor)] {
            let c = cell(name, image, width: width, color: color)
            c.birthRate = 0
            c.lifetime = 1.15
            c.lifetimeRange = 0.35
            c.velocity = r * 4.2
            c.velocityRange = r * 1.6
            c.emissionLongitude = .pi / 2
            c.emissionRange = 1.25
            c.yAcceleration = -r * 7.5
            c.spin = 2.5
            c.spinRange = 5
            c.alphaSpeed = -0.75
            puff.append(c)
        }
        burst.emitterCells = puff
    }

    /// A puff of stars and snow out of `at` (layer coordinates); `snowOnly` for the snow it shakes off.
    func puff(at: CGPoint, snowOnly: Bool, size: Float = 1) {
        burst.emitterPosition = at
        for name in ["gold", "white", "red", "green"] { burst.setValue(snowOnly ? 0 : 70 * size, forKeyPath: "emitterCells.\(name).birthRate") }
        burst.setValue((snowOnly ? 140 : 45) * size, forKeyPath: "emitterCells.flake.birthRate")
        burst.seed = UInt32.random(in: 0...UInt32.max)
        burst.beginTime = CACurrentMediaTime()
        burst.birthRate = 1
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.09) { [weak self] in self?.burst.birthRate = 0 }
    }
}

extension Costume {
    var isSanta: Bool { outfit?.id == "santa" }
}

extension Goo {
    /// The hat's own frame on the head: its origin a little under the crown, `x` across and `y` up, turned and tipped with the face.
    func hatFrame(_ ring: [V]) -> (o: V, x: V, y: V) {
        let r = radius, tilt = actTilt()
        let top = rim(ring, 1.5 * .pi)
        let x = rotate((rim(ring, 1.5 * .pi + 0.7) - rim(ring, 1.5 * .pi - 0.7)).unit, tilt)
        let y = V(x.y, -x.x)
        let o = top - y * (0.3 * r) + V(turned(0, -0.8).x * r * 0.5, 0)
        return (c + rotate(o - c, tilt), x, y)
    }

    /// Put on just now, or the day's first look at it: a hop, the lights all flash, and a puff of stars out of the pompom.
    func yuleDressUp() {
        celebrate()
        costume.yule.flashAt = clock
        costume.yule.burstAt = clock
        costume.yule.bendV -= 4
        if !silenced, let pom = costume.yule.pomAt { costume.yule.puff(at: L(pom), snowOnly: false, size: 1.3) }
    }

    func drawYule(_ skin: CGPath, _ dt: CGFloat) {
        let k = costume, y = k.yule, r = radius, ring = smoothedSkin()
        for layer in k.layers { layer.path = nil }
        for layer in [k.apronArt, k.tailArt, k.spoutArt] + k.props + k.sprites { layer.isHidden = true }
        y.cells(r)
        if puddle { y.clear(); return }
        let petted = clock - k.pettedAt < 1.2

        // How the hat's tip hangs: flopped over to the side, perking up when surprised or pleased, drooping when it is
        // sorry, stuck or asleep; it lags behind every move and bounces on a hop or a landing.
        var bendGoal: CGFloat = 0.86, swingGoal: CGFloat = 0
        if sleeping { bendGoal = 1.05 }
        else if oops || guilty || acting == "trouble" { bendGoal = 1.12 }
        else if pop > 0.3 { bendGoal = 0.45 }
        else if happy { bendGoal = 0.62 }
        else if mode == .grabbed { bendGoal = 0.95 }
        switch acting {
        case "think": swingGoal = 0.12 * sin(t * 1.3)
        case "listen": swingGoal = 0.1 * sin(t * 3.4)
        case "run", "search": swingGoal = 0.05 * sin(t * 7)
        default: break
        }
        let lag = clamp(-v.x / 800, -0.55, 0.55) + (dizzy ? 0.4 * sin(t * 9) : 0)
        let jolt = dt > 0 ? (v.y - y.lastV.y) / dt : 0
        if abs(jolt) > 2500 { y.bendV += clamp(jolt, -30000, 30000) * 0.00012; y.bellV += clamp(jolt, -30000, 30000) * 0.0003 }
        if petted && !y.pettedSeen { y.bellV += 9; y.swingV -= 2.5 }   // stroked: the bell jingles
        y.pettedSeen = petted
        if sleeping != y.asleep { fallAsleep(sleeping) }
        k.spring(&y.swing, &y.swingV, to: swingGoal + lag, k: 150, damping: 7, dt)
        k.spring(&y.bend, &y.bendV, to: bendGoal, k: 120, damping: 7.5, dt)
        k.spring(&y.bellA, &y.bellV, to: -y.swing * 0.5 + clamp(-v.x / 1200, -0.6, 0.6), k: 240, damping: 4.5, dt)
        k.spring(&y.tail, &y.tailV, to: clamp(-v.x / 700, -0.7, 0.7) + clamp(v.y / 2500, -0.3, 0.3), k: 110, damping: 6, dt)
        y.lastV = v

        drawScarf(ring)
        drawHat(ring)
        // the snow falls from a little above its head, across a little more than its width
        let f = hatFrame(ring)
        y.snow.emitterPosition = L(f.o + f.y * (1.9 * r))
        y.snow.emitterSize = CGSize(width: r * 3.4, height: 1)

        // rosy cheeks in the cold, deeper when stroked
        let cheeks = CGMutablePath(), q = (mouthAt - c) * (1 / r)
        if !dizzy {
            for side in [CGFloat(-1), 1] {
                let at = turned(q.x + side * 0.46, q.y - 0.14)
                cheeks.addPath(ellipse(V(c.x + at.x * r, mouthAt.y - r * 0.14), r * 0.12 * at.squeeze, r * 0.065))
            }
        }
        y.cheeks.shadowRadius = max(1, r * (petted ? 0.12 : 0.07))
        y.cheeks.opacity = petted || happy ? 1 : sleeping ? 0.6 : 0.8
        y.cheeks.path = cheeks

        // a job done: the lights flash together and the pompom throws out stars and snow (not for being stroked)
        if happy && !y.wasHappy && !petted && !silenced, let pom = y.pomAt {
            y.flashAt = clock
            y.burstAt = clock
            y.puff(at: L(pom), snowOnly: false)
        }
        y.wasHappy = happy
        placeLights()
    }

    /// Asleep, snow begins to fall round it and settles on its hat over half a minute; woken, it shakes it off.
    func fallAsleep(_ now: Bool) {
        let y = costume.yule
        y.asleep = now
        if now {
            y.snow.birthRate = silenced ? 0 : 1
            y.snow.beginTime = CACurrentMediaTime()
            let settle = CABasicAnimation(keyPath: "opacity")
            settle.fromValue = 0; settle.toValue = 1; settle.duration = 30
            settle.timingFunction = CAMediaTimingFunction(name: .easeOut)
            y.snowCap.opacity = 1
            y.snowCap.add(settle, forKey: "settle")
        } else {
            y.snow.birthRate = 0
            let lying = y.snowCap.presentation()?.opacity ?? y.snowCap.opacity
            y.snowCap.removeAnimation(forKey: "settle")
            y.snowCap.opacity = 0
            guard lying > 0.12 else { return }
            let off = CABasicAnimation(keyPath: "opacity")
            off.fromValue = lying; off.toValue = 0; off.duration = 0.25
            y.snowCap.add(off, forKey: "off")
            y.shakeAt = clock
            y.swingV += 7; y.bellV += 14; y.tailV -= 4
            kick(70)
            if !silenced, let pom = y.pomAt { y.puff(at: L(mix(pom, c + V(0, -radius), 0.5)), snowOnly: true, size: Float(lying)) }
        }
    }

    // MARK: the hat

    func drawHat(_ ring: [V]) {
        let y = costume.yule, r = radius, f = hatFrame(ring)
        func H(_ a: CGFloat, _ b: CGFloat) -> V { f.o + f.x * (a * r) + f.y * (b * r) }
        func brimLine(_ a: CGFloat) -> CGFloat { 0.12 - 0.34 * a * a }

        // The cone, a tapering tube along a bent spine: straight up out of the brim, then over to the side.
        let side: CGFloat = 1, theta = side * (0.3 + 1.55 * y.bend) + y.swing
        let along = V(sin(theta), cos(theta))
        let b0 = V(0, 0.16), tip = V(0.05 * side, 0.92) + along * 0.84
        let c1 = b0 + V(0, 0.62), c2 = tip - along * 0.5
        func spine(_ s: CGFloat) -> (p: V, n: V, w: CGFloat) {
            let u = 1 - s
            let p = b0 * (u * u * u) + c1 * (3 * u * u * s) + c2 * (3 * u * s * s) + tip * (s * s * s)
            let d = (c1 - b0) * (3 * u * u) + (c2 - c1) * (6 * u * s) + (tip - c2) * (3 * s * s)
            let n = V(-d.unit.y, d.unit.x)   // to the left of the way up: the outside of the bend
            return (p, n, 0.04 + 0.8 * pow(u, 1.15))
        }
        let steps = 22
        let samples = (0...steps).map { spine(CGFloat($0) / CGFloat(steps)) }
        var outline: [V] = [H(-0.84, brimLine(-0.84))]
        for s in samples { outline.append(H(s.p.x + s.n.x * s.w, s.p.y + s.n.y * s.w)) }
        for s in samples.reversed() { outline.append(H(s.p.x - s.n.x * s.w, s.p.y - s.n.y * s.w)) }
        outline.append(H(0.84, brimLine(0.84)))
        for a in stride(from: CGFloat(0.6), through: -0.6, by: -0.3) { outline.append(H(a, brimLine(a))) }
        let cone = smoothClosed(outline)
        let box = cone.boundingBoxOfPath.insetBy(dx: -1, dy: -1)
        y.hat.frame = box
        var home = CGAffineTransform(translationX: -box.minX, y: -box.minY)
        y.hatMask.path = cone.copy(using: &home)
        y.hat.isHidden = false
        y.hatEdge.lineWidth = max(0.6, r * 0.035)
        y.hatEdge.path = cone

        // the light: a soft sheen down the outside of the bend, the shadow side, and two creases on the inside of the fold
        func band(_ from: CGFloat, _ to: CGFloat, _ inner: (CGFloat) -> CGFloat, _ outer: (CGFloat) -> CGFloat, _ way: CGFloat) -> CGPath {
            var a: [V] = [], b: [V] = []
            for i in 0...12 {
                let s = mix(from, to, CGFloat(i) / 12), q = spine(s), u = CGFloat(i) / 12
                a.append(H(q.p.x + q.n.x * q.w * inner(u) * way, q.p.y + q.n.y * q.w * inner(u) * way))
                b.append(H(q.p.x + q.n.x * q.w * outer(u) * way, q.p.y + q.n.y * q.w * outer(u) * way))
            }
            return smoothClosed(a + b.reversed())
        }
        y.hatSheen.path = band(0.08, 0.62, { 0.28 + 0.1 * $0 }, { 0.28 + 0.1 * $0 + 0.32 * sin($0 * .pi) }, 1)
        y.hatShade.path = band(0.04, 0.96, { 0.5 + 0.2 * $0 }, { _ in 1.02 }, -1)
        let creases = CGMutablePath()
        let fold = clamp(y.bend, 0.3, 1.2)
        creases.addPath(band(0.42, 0.68, { _ in 0.98 }, { 0.98 - 0.55 * fold * sin($0 * .pi) }, -1))
        creases.addPath(band(0.56, 0.74, { _ in 0.05 }, { 0.05 + 0.35 * fold * sin($0 * .pi) }, -1))
        y.hatCrease.path = creases

        // The fur brim, in soft puffs round the head, shaded underneath, a few strokes of fur on it.
        let brim = CGMutablePath(), lifted = CGMutablePath(), furStrokes = CGMutablePath()
        for i in 0...8 {
            let a = -0.92 + CGFloat(i) * 0.23, rr = (i % 2 == 0 ? 0.185 : 0.16) * r * (1 - 0.15 * abs(a))
            let p = H(a, brimLine(a) + (i % 2 == 0 ? 0.01 : -0.01))
            brim.addPath(ellipse(p, rr, rr * 0.92))
            lifted.addPath(ellipse(p + f.y * (rr * 0.42), rr, rr * 0.92))
            if i > 0 && i < 8 {
                let q = H(a + 0.04, brimLine(a) + 0.02), d = rotate(f.y, 0.5 * (i % 2 == 0 ? 1 : -1))
                furStrokes.move(to: L(q)); furStrokes.addQuadCurve(to: L(q + d * (r * 0.09)), control: L(q + d * (r * 0.06) + f.x * (r * 0.02)))
            }
        }
        y.brim.path = brim
        y.brimShade.path = brim.subtracting(lifted)
        y.brimFur.lineWidth = max(0.4, r * 0.022)
        y.brimFur.path = furStrokes

        // the pompom: a ball of the same fur at the tip, and the little bell hanging from it
        let pomAt = H(tip.x, tip.y), pom = CGMutablePath(), pomLifted = CGMutablePath(), pr = r * 0.2
        pom.addPath(ellipse(pomAt, pr * 0.82, pr * 0.82))
        for k in 0..<7 {
            let a = CGFloat(k) / 7 * 2 * .pi + 0.3, p = pomAt + V(cos(a), sin(a)) * (pr * 0.5)
            pom.addPath(ellipse(p, pr * 0.52, pr * 0.52))
            pomLifted.addPath(ellipse(p + V(-0.25, -0.45) * pr, pr * 0.52, pr * 0.52))
        }
        pomLifted.addPath(ellipse(pomAt + V(-0.25, -0.45) * pr, pr * 0.82, pr * 0.82))
        y.pom.path = pom
        y.pomShade.path = pom.subtracting(pomLifted)
        y.pomAt = pomAt
        drawBell(pomAt + V(0, pr * 0.95))

        // snow lying on the hat while it sleeps: along the top of the brim, the outside of the bend and the pompom
        let cap = CGMutablePath()
        for i in 0...7 {
            let a = -0.8 + CGFloat(i) * 0.23
            cap.addPath(ellipse(H(a, brimLine(a) + 0.15), r * (0.11 - 0.03 * abs(a)), r * 0.075))
        }
        for i in 0...6 {
            let q = spine(0.3 + CGFloat(i) * 0.09)
            cap.addPath(ellipse(H(q.p.x + q.n.x * (q.w + 0.01), q.p.y + q.n.y * (q.w + 0.01)), r * (0.1 - 0.008 * CGFloat(i)), r * 0.07))
        }
        cap.addPath(ellipse(pomAt + V(0, -pr * 0.75), pr * 0.6, pr * 0.32))
        y.snowCap.shadowRadius = max(0.5, r * 0.03)
        y.snowCap.path = cap

        // the wet shine is goo's, and never shows through the hat
        if let shine = gloss.path { gloss.path = shine.subtracting(cone.union(brim)) }
    }

    /// A small gold jingle bell hanging from the pompom, swinging on its own.
    func drawBell(_ at: V) {
        let y = costume.yule, r = radius, s = r * 0.24
        func B(_ x: CGFloat, _ yy: CGFloat) -> CGPoint { L(at + rotate(V(x * s, yy * s), y.bellA)) }
        let body = CGMutablePath()
        body.move(to: B(0, 0))
        body.addCurve(to: B(0.44, 0.62), control1: B(0.3, 0), control2: B(0.4, 0.3))
        body.addQuadCurve(to: B(0.56, 0.84), control: B(0.48, 0.8))
        body.addLine(to: B(-0.56, 0.84))
        body.addQuadCurve(to: B(-0.44, 0.62), control: B(-0.48, 0.8))
        body.addCurve(to: B(0, 0), control1: B(-0.4, 0.3), control2: B(-0.3, 0))
        body.closeSubpath()
        y.bell.lineWidth = max(0.4, r * 0.02)
        y.bell.path = body
        let mark = CGMutablePath()
        let slot = CGMutablePath()
        slot.move(to: B(-0.32, 0.6)); slot.addLine(to: B(0.32, 0.6))
        mark.addPath(slot.copy(strokingWithWidth: max(0.4, s * 0.09), lineCap: .round, lineJoin: .round, miterLimit: 1))
        let q = B(0, 0.95)
        mark.addEllipse(in: CGRect(x: q.x - s * 0.13, y: q.y - s * 0.13, width: s * 0.26, height: s * 0.26))
        y.bellMark.path = mark
        let shine = B(-0.18, 0.28)
        y.bellShine.path = CGPath(ellipseIn: CGRect(x: shine.x - s * 0.08, y: shine.y - s * 0.12, width: s * 0.16, height: s * 0.24), transform: nil)
    }

    // MARK: the scarf

    /// A knitted green scarf round the bottom of the head, clear of the mouth, knotted on one side with two loose ends that
    /// hang down and lag behind it, striped and fringed in cream.
    func drawScarf(_ ring: [V]) {
        let y = costume.yule, r = radius
        func S(_ x: CGFloat, _ yy: CGFloat) -> V { V(c.x + turned(x, yy).x * r, c.y + yy * r) }
        func mid(_ x: CGFloat) -> CGFloat { 0.68 + 0.1 * (1 - x * x) }
        let ink = max(0.8, r * 0.045)
        let skin = body.path ?? skinPath(ring)
        let within = memo(50, [c.x, c.y, r] + ring.flatMap { [$0.x, $0.y] }) {
            skin.subtracting(skin.copy(strokingWithWidth: ink * 2, lineCap: .round, lineJoin: .round, miterLimit: 1))
        } ?? skin
        var top: [V] = [], bottom: [V] = []
        for i in 0...22 {
            let x = -1.1 + CGFloat(i) * 0.1
            top.append(S(x, mid(x) - 0.16)); bottom.append(S(x, mid(x) + 0.16))
        }
        let band = smoothOpen(top + bottom.reversed()).intersection(within)
        // knit: short ribs across it, and a cream stripe near each edge
        let ribs = CGMutablePath(), stripes = CGMutablePath()
        for i in 0...20 {
            let x = -1.0 + CGFloat(i) * 0.1
            ribs.move(to: L(S(x, mid(x) - 0.1))); ribs.addLine(to: L(S(x + 0.02, mid(x) + 0.1)))
        }
        for edge in [CGFloat(-0.095), 0.095] {
            var line: [V] = []
            for i in 0...22 { let x = -1.1 + CGFloat(i) * 0.1; line.append(S(x, mid(x) + edge)) }
            let p = CGMutablePath(); p.addLines(between: line.map(L))
            stripes.addPath(p.copy(strokingWithWidth: r * 0.035, lineCap: .butt, lineJoin: .round, miterLimit: 1))
        }
        // the knot and the two ends hanging from it
        let kx: CGFloat = 0.42, knot = S(kx, mid(kx) + 0.02)
        func end(_ root: V, angle: CGFloat, length: CGFloat, width: CGFloat) -> (CGPath, [V], CGPath) {
            let d = V(sin(angle), cos(angle)), n = d.normal
            let bow = n * (r * 0.06 * (y.tail - angle * 0.2))
            let tipC = root + d * (length * r), m = mix(root, tipC, 0.5) + bow
            let w0 = width * r * 0.5, w1 = width * r * 0.44
            let shape = CGMutablePath()
            shape.move(to: L(root + n * w0))
            shape.addQuadCurve(to: L(tipC + n * w1), control: L(m + n * ((w0 + w1) / 2)))
            shape.addLine(to: L(tipC - n * w1))
            shape.addQuadCurve(to: L(root - n * w0), control: L(m - n * ((w0 + w1) / 2)))
            shape.closeSubpath()
            let bars = CGMutablePath()
            for at in [CGFloat(0.58), 0.78] {
                let p = mix(root, tipC, at) + bow * (1 - abs(at * 2 - 1))
                bars.move(to: L(p + n * w1)); bars.addLine(to: L(p - n * w1))
            }
            let fringeAt = (0..<4).map { tipC + n * (w1 * (-0.75 + 0.5 * CGFloat($0))) }
            return (shape, fringeAt.map { $0 + d * (r * 0.1) + n * (r * 0.015 * sin(t * 3 + $0.x)) } + fringeAt,
                    bars.copy(strokingWithWidth: r * 0.06, lineCap: .butt, lineJoin: .round, miterLimit: 1).intersection(shape))
        }
        let front = end(knot + V(-0.02 * r, 0.05 * r), angle: 0.1 + y.tail, length: 0.62, width: 0.21)
        let back = end(knot + V(0.07 * r, 0.04 * r), angle: 0.5 + y.tail * 0.8, length: 0.5, width: 0.19)
        let knotShape = ellipse(knot, r * 0.15 * turned(kx, mid(kx)).squeeze, r * 0.13)
        let scarf = CGMutablePath()
        scarf.addPath(band); scarf.addPath(front.0); scarf.addPath(knotShape)
        y.scarfBack.path = back.0
        y.scarf.path = scarf
        // in shadow: the bottom edge where it wraps under, and round the knot
        var up = CGAffineTransform(translationX: 0, y: r * 0.12)
        let lower = band.subtracting(band.copy(using: &up) ?? band)
        let shade = CGMutablePath()
        shade.addPath(lower)
        shade.addPath(ellipse(knot + V(0, r * 0.06), r * 0.15, r * 0.05).intersection(knotShape))
        y.scarfShade.path = shade
        y.scarfRib.path = ribs.copy(strokingWithWidth: max(0.4, r * 0.022), lineCap: .round, lineJoin: .round, miterLimit: 1).intersection(band)
        let cream = CGMutablePath()
        cream.addPath(stripes.intersection(band)); cream.addPath(front.2); cream.addPath(back.2)
        y.scarfStripe.path = cream
        let tassels = CGMutablePath()
        for set in [front.1, back.1] {
            let half = set.count / 2
            for i in 0..<half { tassels.move(to: L(set[half + i])); tassels.addLine(to: L(set[i])) }
        }
        y.fringe.lineWidth = max(0.5, r * 0.035)
        y.fringe.path = tassels
    }

    // MARK: the lights

    /// Where every bulb is this frame and how bright: in the hat's fur, and wound round each strand that holds a window.
    /// Also between full drawings (`coastCostume`), since the strands sway on their own.
    func placeLights() {
        let y = costume.yule, r = radius
        guard costume.isSanta, !puddle, y.pomAt != nil else { return }
        if abs(y.bulbsFor - r) > 0.5 { shapeBulbs() }
        var spots: [(p: V, out: V, order: CGFloat)] = []
        let wire = CGMutablePath()
        // along the brim, hanging from a little swag of wire
        let f = hatFrame(smoothedSkin())
        func H(_ a: CGFloat, _ b: CGFloat) -> V { f.o + f.x * (a * r) + f.y * (b * r) }
        func brimLine(_ a: CGFloat) -> CGFloat { 0.12 - 0.34 * a * a }
        let along: [CGFloat] = [-0.66, -0.33, 0, 0.33, 0.66]
        var last: V?
        for (i, a) in along.enumerated() {
            let p = H(a, brimLine(a) - 0.03)
            let down = (f.y * -1 + f.x * (a * 0.35)).unit
            spots.append((p, down, CGFloat(i) * 0.5))
            if let from = last { wire.move(to: L(from)); wire.addQuadCurve(to: L(p), control: L(mix(from, p, 0.5) + f.y * (-0.09 * r))) }
            last = p
        }
        // round each strand holding the window, from the body out to the glass
        if handHome == nil {
            for i in 0..<3 where reach[i] > 0.45 {
                let a = anchor[i], d = (a - c).unit, n = d.normal
                let base = c + d * (r * 0.55), tip = mix(base, a, reach[i]), length = (tip - base).length
                guard length > r * 1.2 else { continue }   // too short to wind lights round without crowding the face
                let sag = V(0, (1.5 + sin(CGFloat(clock) * 1.3 + CGFloat(i))) * min(1, length / 40))
                let middle = mix(base, tip, 0.5) + sag, control = middle * 2 - mix(base, tip, 0.5)
                func Q(_ s: CGFloat) -> V { base * ((1 - s) * (1 - s)) + control * (2 * (1 - s) * s) + tip * (s * s) }
                let neck = clamp(r * 0.32 * (22 / max(22, length)), 1.7, r * 0.32)
                let count = length > r * 2.2 ? 3 : length > r * 1.6 ? 2 : 1
                for j in 0..<count {
                    let s = count == 3 ? 0.3 + CGFloat(j) * 0.24 : count == 2 ? 0.42 + CGFloat(j) * 0.3 : 0.62
                    let way: CGFloat = (j + i) % 2 == 0 ? 1 : -1
                    let p = Q(s) + n * (way * neck * 0.55)
                    spots.append((p, (n * way + d * 0.25).unit, 3 + CGFloat(j)))
                }
                // the wire wound round it
                var coil: [V] = []
                for k in 0...28 {
                    let s = 0.12 + 0.8 * CGFloat(k) / 28
                    coil.append(Q(s) + n * (neck * 0.8 * sin(CGFloat(k) / 28 * 2 * .pi * 3.2)))
                }
                wire.addLines(between: coil.map(L))
            }
        }
        y.wire.lineWidth = max(0.5, r * 0.035)
        y.wire.path = wire
        y.used = min(spots.count, y.bulbs.count)
        for (i, bulb) in y.bulbs.enumerated() {
            guard i < y.used else { bulb.isHidden = true; continue }
            let spot = spots[i]
            bulb.position = L(spot.p)
            bulb.setAffineTransform(CGAffineTransform(rotationAngle: atan2(-spot.out.y, spot.out.x)))
            bulb.isHidden = false
        }
        lightUp(spots.map(\.order))
    }

    /// One bulb at rest, pointing along +x from where it sits on the wire: its cap, the glass, a glint.
    func shapeBulbs() {
        let y = costume.yule, r = radius
        y.bulbsFor = r
        let glass = CGPath(ellipseIn: CGRect(x: r * 0.03, y: -r * 0.075, width: r * 0.21, height: r * 0.15), transform: nil)
        let cap = CGPath(roundedRect: CGRect(x: -r * 0.015, y: -r * 0.045, width: r * 0.065, height: r * 0.09), cornerWidth: r * 0.015, cornerHeight: r * 0.015, transform: nil)
        let glint = CGPath(ellipseIn: CGRect(x: r * 0.08, y: r * 0.005, width: r * 0.06, height: r * 0.035), transform: nil)
        for bulb in y.bulbs {
            bulb.path = glass
            bulb.shadowRadius = max(1.2, r * 0.2)
            (bulb.sublayers?[0] as? CAShapeLayer)?.path = glint
            (bulb.sublayers?[1] as? CAShapeLayer)?.path = cap
        }
    }

    /// How bright each bulb is. Left alone they twinkle by themselves (Core Animation); asleep they glow low and slow;
    /// working, a wave of light runs out along them toward the window; a job done, they flash together; stuck, one or two
    /// flicker. Quiet, they simply stay lit.
    func lightUp(_ order: [CGFloat]) {
        let y = costume.yule
        let flashing = clock - y.flashAt < 1.5 || (happy && clock - costume.pettedAt >= 1.2)
        let mode = silenced ? "steady" : flashing ? "flash" : acting == "trouble" ? "flicker" : acting != nil ? "chase"
            : sleeping ? "sleep" : "twinkle"
        if mode != y.lightMode {
            y.lightMode = mode
            for bulb in y.bulbs { bulb.removeAnimation(forKey: "twinkle"); bulb.opacity = 1 }
            if mode == "twinkle" || mode == "sleep" {
                let now = CACurrentMediaTime()
                for (i, bulb) in y.bulbs.enumerated() {
                    let twinkle = CABasicAnimation(keyPath: "opacity")
                    twinkle.fromValue = mode == "sleep" ? 0.55 : 1
                    twinkle.toValue = mode == "sleep" ? 0.22 : 0.42
                    twinkle.duration = mode == "sleep" ? 2.6 : 0.8 + Double((i * 7) % 11) * 0.13
                    twinkle.autoreverses = true
                    twinkle.repeatCount = .infinity
                    twinkle.beginTime = now - Double((i * 5) % 9) * 0.37
                    twinkle.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
                    twinkle.preferredFrameRateRange = CAFrameRateRange(minimum: 8, maximum: 30, preferred: 20)
                    bulb.add(twinkle, forKey: "twinkle")
                    bulb.opacity = mode == "sleep" ? 0.4 : 0.8
                }
            }
        }
        for (i, bulb) in y.bulbs.prefix(y.used).enumerated() {
            let o = i < order.count ? order[i] : CGFloat(i)
            var bright: CGFloat
            switch mode {
            case "flash": bright = (t * 3.2 + o * 0.0).truncatingRemainder(dividingBy: 1) < 0.55 ? 1 : 0.3
            case "chase": bright = 0.28 + 0.72 * pow(max(0, cos(2 * .pi * (t * 1.3 - o * 0.2))), 4)
            case "flicker": bright = i % 4 == 1 ? 0.15 + 0.85 * abs(sin(t * 31 + CGFloat(i) * 2.3) * sin(t * 7.7 + CGFloat(i))) : 0.85
            case "steady": bright = 0.85
            default: continue   // Core Animation's
            }
            bulb.opacity = Float(bright)
            bulb.shadowOpacity = Float(0.35 + 0.6 * bright)
        }
        if mode == "twinkle" || mode == "sleep" { for bulb in y.bulbs { bulb.shadowOpacity = onDark ? 1 : 0.85 } }
    }

    // MARK: shapes

    /// A closed, smooth curve through the midpoints of `points`, each point its control.
    func smoothClosed(_ points: [V]) -> CGPath {
        let path = CGMutablePath(), n = points.count
        guard n > 2 else { return path }
        path.move(to: L(mix(points[n - 1], points[0], 0.5)))
        for i in 0..<n { path.addQuadCurve(to: L(mix(points[i], points[(i + 1) % n], 0.5)), control: L(points[i])) }
        path.closeSubpath()
        return path
    }
    func smoothOpen(_ points: [V]) -> CGPath { smoothClosed(points) }
}
