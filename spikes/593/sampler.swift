import CoreGraphics
import Foundation

let seconds = Double(CommandLine.arguments.dropFirst().first ?? "30") ?? 30
let deadline = Date().addingTimeInterval(seconds)
var last = CGPoint(x: -1, y: -1)
while Date() < deadline {
    let location = CGEvent(source: nil)?.location ?? CGPoint(x: -2, y: -2)
    if location != last {
        print(String(format: "%.3f pointer %.0f,%.0f", Date().timeIntervalSince1970, location.x, location.y))
        fflush(stdout)
        last = location
    }
    usleep(50_000)
}
