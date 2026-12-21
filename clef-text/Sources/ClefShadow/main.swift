import CoreML
import FluidUse
import Foundation

// Private stdin/stdout only. Never print user text or errors containing model inputs.
func emit(_ row: [String: Any]) throws {
    var data = try JSONSerialization.data(withJSONObject: row, options: [.sortedKeys])
    data.append(10)
    try FileHandle.standardOutput.write(contentsOf: data)
}

let buckets = [256, 512, 1024, 2048]
let home = FileManager.default.homeDirectoryForCurrentUser
let directory = home.appendingPathComponent(".local/share/clef-text-shadow")
let units = MLComputeUnits.cpuAndNeuralEngine

enum Failure: Error { case malformed, missingANE, missingFunction, invalidOutput }

// Query the actual compiled package for each function. Compute-plan preference is
// placement evidence, not a measurement of elapsed time on the accelerator.
func inspectPlan(_ bundle: URL) async throws {
    for component in ["Decoder", "Head"] {
        let url = bundle.appendingPathComponent("compiled/\(component).mlmodelc")
        for bucket in buckets {
            let name = "L\(bucket)"
            let config = MLModelConfiguration()
            config.computeUnits = units
            config.functionName = name
            let plan = try await MLComputePlan.load(contentsOf: url, configuration: config)
            guard case .program(let program) = plan.modelStructure,
                  let selected = program.functions[name] ?? (program.functions.count == 1 ? program.functions.values.first : nil)
            else { throw Failure.missingFunction }
            var counts = [String: Int]()
            var costs = [String: Double]()
            func visit(_ block: MLModelStructure.Program.Block) {
                for op in block.operations {
                    let device: String
                    switch plan.deviceUsage(for: op)?.preferred {
                    case .neuralEngine: device = "ane"
                    case .gpu: device = "gpu"
                    case .cpu: device = "cpu"
                    default: device = "unknown"
                    }
                    counts[device, default: 0] += 1
                    costs[device, default: 0] += plan.estimatedCost(of: op)?.weight ?? 0
                    op.blocks.forEach(visit)
                }
            }
            visit(selected.block)
            try emit(["component": component, "bucket": bucket, "preferred": counts, "cost": costs])
        }
    }
}

func decide(_ line: String, _ manager: ClefTextManager) async throws -> [String: Any] {
    guard let request = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
          let state = request["state"] as? [String: Any],
          let fields = request["questions"] as? [String: [String: Any]],
          fields["lease"] != nil
    else { throw Failure.malformed }
    // Preserve deterministic ordering across JSON decoders. Fixed model or
    // effort choices are omitted from the compact native Auto questions.
    let order = fields["route"] == nil
        ? ["model", "effort", "sol_effort", "astra_effort", "lease"] : ["route", "lease"]
    guard Set(fields.keys).isSubset(of: Set(order)) else { throw Failure.malformed }
    var questions: [(id: String, question: ClefQuestion)] = []
    var optionCount = 0
    for id in order where fields[id] != nil {
        guard let field = fields[id], field["type"] as? String == "choice",
              let criteria = field["criteria"] as? [String: String],
              !criteria.isEmpty, criteria.count <= 32
        else { throw Failure.malformed }
        optionCount += criteria.count
        guard optionCount <= 96 else { throw Failure.malformed }
        questions.append((id, .choice(instructions: field["instructions"] as? String, criteria: criteria)))
    }
    // The Swift encoder silently clips the state when it fills the last bucket.
    // Reject even exact fits rather than counting a possibly clipped comparison.
    let record = try await manager.encode(state: state, questions: questions)
    if record.inputIDs.count >= buckets.last! { return ["error": "context_limit"] }
    let result = try await manager.answer(state: state, questions: questions)
    var answers = [String: Any]()
    for answer in result.answers {
        guard answer.probabilities.allSatisfy({ $0.isFinite }) else { throw Failure.invalidOutput }
        answers[answer.questionID] = [
            "choice": answer.choice,
            "probabilities": Dictionary(uniqueKeysWithValues: zip(answer.optionIDs, answer.probabilities.map(Double.init)))
        ] as [String: Any]
    }
    return ["answers": answers, "tokens": result.inputTokens, "bucket": result.bucket,
            "decoder_ms": result.decoderMilliseconds, "head_ms": result.headMilliseconds,
            "model_ms": result.totalMilliseconds]
}

func main() async throws {
    guard MLModel.availableComputeDevices.contains(where: {
        if case .neuralEngine = $0 { return true }
        return false
    }) else { throw Failure.missingANE }
    let mode = CommandLine.arguments.dropFirst().first ?? "--worker"
    let bundle = try await ClefTextModelStore.ensure(cacheDirectory: directory)
    let manager = try await ClefTextManager.load(from: bundle, buckets: buckets, computeUnits: units)
    if mode == "--plan" { return try await inspectPlan(bundle) }
    guard mode == "--worker" || mode == "--verify" else { throw Failure.malformed }
    let probe = #"{"state":{"task":"Print OK"},"questions":{"route":{"type":"choice","criteria":{"sol_medium":"Simple","astra_medium":"Complex"}},"lease":{"type":"choice","criteria":{"one_call":"Once","user_turn":"Until next turn"}}}}"#
    let check = try await decide(probe, manager)
    guard check["answers"] != nil else { throw Failure.invalidOutput }
    try emit(["ready": true, "units": "cpuAndNeuralEngine", "revision": ClefTextModelStore.revision])
    if mode == "--verify" { try emit(check); return }
    while let line = readLine() {
        do { try emit(try await decide(line, manager)) }
        catch ClefVisionError.tooLong { try emit(["error": "context_limit"]) }
        catch { try emit(["error": "prediction_failed"]) }
    }
}

do { try await main() }
catch {
    // Startup has no user input. Diagnostics for model availability and compilation are safe here.
    FileHandle.standardError.write(Data("ClefShadow startup: \(error)\n".utf8))
    exit(1)
}
