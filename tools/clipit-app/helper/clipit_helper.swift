// JSON command-line helper for ClipIt on macOS. clipit_helper.py の mac 版。
//
// プロトコルは Windows 版と同じ: 標準入力に JSON リクエスト、標準出力に
// {"ok": true, "result": {...}} / {"ok": false, "error": "..."} を返す。
// Windows 版の HWND の代わりに、貼り付け先はアプリのプロセス ID（10 進文字列）で表す。

import AppKit
import ApplicationServices
import Vision

struct Failure: Error { let message: String }

func frontmost() -> NSRunningApplication? { NSWorkspace.shared.frontmostApplication }

func pid(from raw: Any?) throws -> pid_t {
    let value: Int?
    if let text = raw as? String, !text.isEmpty, text.allSatisfy(\.isASCII), text.allSatisfy(\.isNumber) { value = Int(text) }
    else if let number = raw as? Int { value = number }
    else { value = nil }
    guard let value, value > 0, value <= Int(Int32.max) else {
        throw Failure(message: "window には貼り付け先のプロセス ID（10進文字列）を指定してください。")
    }
    return pid_t(value)
}

func waitUntilFrontmost(_ target: pid_t, seconds: Double) -> Bool {
    let deadline = Date().addingTimeInterval(seconds)
    while Date() < deadline {
        if frontmost()?.processIdentifier == target { return true }
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))
    }
    return frontmost()?.processIdentifier == target
}

func paste(_ target: pid_t) throws {
    guard let app = NSRunningApplication(processIdentifier: target) else {
        throw Failure(message: "貼り付け先のアプリが終了しています。")
    }
    if frontmost()?.processIdentifier != target {
        app.activate()
        guard waitUntilFrontmost(target, seconds: 1.5) else {
            throw Failure(message: "貼り付け先を前面にできません。")
        }
    }
    // 先に前面へ戻しておくので、許可が無くても利用者は ⌘V を押すだけで済む。
    let prompt = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
    guard AXIsProcessTrustedWithOptions(prompt) else {
        throw Failure(message: "自動で貼り付けるには、システム設定の「プライバシーとセキュリティ」>「アクセシビリティ」で ClipIt を許可してください。")
    }
    let source = CGEventSource(stateID: .combinedSessionState)
    let keyV: CGKeyCode = 9
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: source, virtualKey: keyV, keyDown: down) else {
            throw Failure(message: "キー入力を送信できません。")
        }
        event.flags = .maskCommand
        event.post(tap: .cghidEventTap)
    }
}

func recognize(_ path: String) throws -> String {
    let url = URL(fileURLWithPath: path)
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw Failure(message: "画像ファイルを読み込めません。")
    }
    // 認識は OS 内蔵のモデルで端末内だけで行う（画像を外部へ送らない）。
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["ja-JP", "en-US"]
    request.usesLanguageCorrection = true
    try VNImageRequestHandler(cgImage: image).perform([request])
    let text = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        throw Failure(message: "画像から文字を検出できませんでした。")
    }
    return text
}

func dispatch(_ command: String, _ request: [String: Any]) throws -> [String: Any] {
    switch command {
    case "get-foreground":
        guard let app = frontmost() else { return ["window": NSNull()] }
        return ["window": String(app.processIdentifier)]
    case "clipboard-source":
        // ponytail: mac にはクリップボードの持ち主を取る API が無いので、コピー直後の前面アプリで代える。
        // 裏のアプリが書き込んだときは外れる。
        return ["app": frontmost()?.localizedName ?? NSNull()]
    case "paste":
        try paste(try pid(from: request["window"]))
        return [:]
    default:
        guard let path = request["path"] as? String, !path.isEmpty else {
            throw Failure(message: "path には画像ファイルのパスを指定してください。")
        }
        return ["text": try recognize(path)]
    }
}

func respond() -> [String: Any] {
    do {
        let args = CommandLine.arguments
        guard args.count == 2 else { throw Failure(message: "サブコマンドを1つ指定してください。") }
        let command = args[1]
        guard ["get-foreground", "clipboard-source", "paste", "ocr"].contains(command) else {
            throw Failure(message: "未知のサブコマンドです: \(command)")
        }
        let input = FileHandle.standardInput.readDataToEndOfFile()
        guard let request = try? JSONSerialization.jsonObject(with: input) as? [String: Any] else {
            throw Failure(message: "入力を UTF-8 の JSON オブジェクトとして読み取れません。")
        }
        return ["ok": true, "result": try dispatch(command, request)]
    } catch let failure as Failure {
        return ["ok": false, "error": failure.message]
    } catch {
        return ["ok": false, "error": error.localizedDescription]
    }
}

let response = respond()
var output = (try? JSONSerialization.data(withJSONObject: response)) ?? Data(#"{"ok":false,"error":"応答を作れません。"}"#.utf8)
output.append(0x0A)
FileHandle.standardOutput.write(output)
exit(response["ok"] as? Bool == true ? 0 : 1)
