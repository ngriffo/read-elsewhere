import AppKit
import CoreText
import Foundation

// Render the same serif family as the reading interface, using native glyphs.
// The only artwork is a black RE. monogram on a white, rounded Mac icon tile.
let destination = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: destination, withIntermediateDirectories: true)
let font = NSFont(name: "Times New Roman", size: 520)
    ?? NSFont(name: "Times", size: 520)
    ?? NSFont(name: "Times-Roman", size: 520)!
let monogram = NSAttributedString(string: "RE.", attributes: [
    .font: font,
    .foregroundColor: NSColor.black,
    .kern: -8
])
let line = CTLineCreateWithAttributedString(monogram)
let glyphBounds = CTLineGetBoundsWithOptions(line, [.useGlyphPathBounds])
let sizes = [16, 32, 128, 256, 512]

for size in sizes {
    for scale in [1, 2] {
        let pixels = size * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                      isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        bitmap.size = NSSize(width: pixels, height: pixels)
        NSGraphicsContext.saveGraphicsState()
        let context = NSGraphicsContext(bitmapImageRep: bitmap)!
        NSGraphicsContext.current = context
        context.cgContext.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)
        NSColor.white.setFill()
        NSBezierPath(roundedRect: NSRect(x: 56, y: 56, width: 912, height: 912),
                     xRadius: 205, yRadius: 205).fill()
        context.cgContext.textMatrix = .identity
        context.cgContext.textPosition = CGPoint(x: 512 - glyphBounds.midX,
                                                  y: 512 - glyphBounds.midY)
        CTLineDraw(line, context.cgContext)
        NSGraphicsContext.restoreGraphicsState()
        let suffix = scale == 2 ? "@2x" : ""
        let file = destination.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        try bitmap.representation(using: .png, properties: [:])!.write(to: file)
    }
}
print("Rendered Read Elsewhere icon using \(font.fontName)")
