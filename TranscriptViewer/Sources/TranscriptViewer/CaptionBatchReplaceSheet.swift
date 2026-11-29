import CaptionRender
import SwiftUI
import TranscriptCore

/// 字幕の一括置換: find → replace over one movie's captions, previewed title by title with its
/// position and its text before and after, applied as one step that is written beside the plan
/// and can be undone step by step, as many times as wanted (user, 2026-11-26). The written file
/// is `CaptionEdits`, which the viewer, the export and caption-burn already apply to the plan.
@MainActor @Observable
final class CaptionBatchDraft: Identifiable {
    /// One applied replacement: what it looked for, and every title it changed with the text it
    /// left there, so the sheet can show the state after the replacement.
    struct Step: Identifiable {
        let id = UUID()
        let find: String
        let replace: String
        let changes: [CaptionBatchReplace.Change]
        let at: Date
    }

    let movie: URL
    let plan: CaptionPlan
    private(set) var edits: CaptionEdits
    var find = ""
    var replace = ""
    var caseSensitive = false
    private(set) var steps: [Step] = []
    /// The edits before each step, last one last: 元に戻す walks back through them.
    private var undoStack: [CaptionEdits] = []
    var issue: String?
    /// Runs after every write, so the captions on the movie are the text just saved.
    var reload: () -> Void = {}

    var url: URL { DeliveryCaptions.sibling(of: movie, CaptionEdits.suffix) }

    init(movie: URL) throws {
        self.movie = movie
        plan = try CaptionPlan.decode(Data(contentsOf: DeliveryCaptions.planURL(for: movie)))
        edits = try CaptionEdits.load(beside: movie)
    }

    /// The titles the current find/replace would change, in plan order.
    var changes: [CaptionBatchReplace.Change] {
        CaptionBatchReplace.changes(
            plan: plan, edits: edits, find: find, replace: replace,
            caseSensitive: caseSensitive)
    }

    var canUndo: Bool { !undoStack.isEmpty }

    /// Applies the preview as one step: the previous edits are kept for 元に戻す and the new ones
    /// are written before anything is reported as replaced.
    func apply() {
        let found = changes
        guard !found.isEmpty else { return }
        let next = CaptionBatchReplace.applying(found, to: edits, plan: plan)
        guard write(next) else { return }
        undoStack.append(edits)
        edits = next
        steps.append(Step(find: find, replace: replace, changes: found, at: Date()))
        reload()
    }

    /// The last step undone: its edits written back, its record gone.
    func undo() {
        guard let previous = undoStack.last else { return }
        guard write(previous) else { return }
        undoStack.removeLast()
        edits = previous
        if !steps.isEmpty { steps.removeLast() }
        reload()
    }

    /// The edits written beside the movie, once they apply to the plan; false (with `issue`)
    /// otherwise. An empty set removes the file, as the editor's 編集をすべて消す does.
    private func write(_ edits: CaptionEdits) -> Bool {
        do {
            _ = try CaptionEdits.decode(edits.encoded()).applied(to: plan)
            if edits.isEmpty {
                try CaptionEdits.remove(beside: movie)
            } else {
                try edits.store(beside: movie)
            }
            issue = nil
            return true
        } catch {
            issue = "保存できません: \(error)"
            return false
        }
    }
}

struct CaptionBatchReplaceSheet: View {
    @Bindable var draft: CaptionBatchDraft
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            ScrollView { content.padding() }
            Divider()
            footer.padding()
        }
        .frame(width: 720, height: Self.height)
    }

    static var height: CGFloat {
        ((NSScreen.main?.visibleFrame.height ?? 900) * 0.85).rounded()
    }

    var content: some View {
        VStack(alignment: .leading, spacing: 16) {
            fieldRow("検索", text: $draft.find)
            fieldRow("置換後", text: $draft.replace)
            Toggle("大文字と小文字を区別", isOn: $draft.caseSensitive)
                .toggleStyle(.checkbox)
                .font(.caption)
            preview
            if !draft.steps.isEmpty { appliedSteps }
        }
    }

    func fieldRow(_ title: String, text: Binding<String>) -> some View {
        HStack {
            Text(title).frame(width: 64, alignment: .trailing)
            TextField(title, text: text)
                .textFieldStyle(.roundedBorder)
                .accessibilityLabel("字幕の一括置換の\(title)")
        }
    }

    /// What 適用 will do: every title holding the text, where it is, and its text before and
    /// after (user, 2026-11-26).
    var preview: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("置換前 → 置換後（\(draft.changes.count)件）")
                .font(.headline)
            if draft.find.isEmpty {
                Text("検索する文字を入力してください").font(.caption).foregroundStyle(.secondary)
            } else if draft.changes.isEmpty {
                Text("この文字を含む字幕はありません").font(.caption).foregroundStyle(.secondary)
            } else {
                rows(draft.changes, showsBefore: true)
            }
        }
    }

    /// The state each earlier replacement left, newest last: the same rows, before struck out
    /// and after as it now reads.
    var appliedSteps: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("置換の記録（\(draft.steps.count)回）").font(.headline)
            ForEach(draft.steps) { step in
                VStack(alignment: .leading, spacing: 4) {
                    Text(
                        "「\(step.find)」→「\(step.replace)」 \(step.changes.count)件 "
                            + step.at.formatted(date: .omitted, time: .standard)
                    )
                    .font(.caption).foregroundStyle(.secondary)
                    rows(step.changes, showsBefore: true)
                }
            }
        }
    }

    func rows(_ changes: [CaptionBatchReplace.Change], showsBefore: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(changes) { change in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(change.position(rate: draft.plan.rate))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .frame(width: 120, alignment: .leading)
                    VStack(alignment: .leading, spacing: 2) {
                        if showsBefore {
                            Text(change.before)
                                .font(.callout)
                                .strikethrough()
                                .foregroundStyle(.secondary)
                        }
                        Text(change.after).font(.callout)
                    }
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel(
                    "\(change.position(rate: draft.plan.rate)) \(change.before) から \(change.after) へ"
                )
            }
        }
    }

    var footer: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let issue = draft.issue {
                Text(issue).foregroundStyle(.red).font(.caption)
            }
            HStack {
                Button("元に戻す") { draft.undo() }
                    .disabled(!draft.canUndo)
                    .keyboardShortcut("z", modifiers: .command)
                    .help("直前の一括置換を、その前の文字に戻します")
                Spacer()
                Button("閉じる") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("適用") { draft.apply() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(draft.changes.isEmpty)
                    .help("表示中の置換を字幕に書き、再生と書き出しに使わせます")
            }
        }
    }
}
