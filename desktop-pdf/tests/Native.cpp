#include "../Job.h"
#include "../ActivationDiagnostics.h"
#include "../HostArguments.h"
#include "ActivationLifetime.h"
#include "ActivationJournal.h"
#include "ActivationJournalNative.h"
#include <iostream>

using namespace pdf;
template<typename F> void Reject(F function) {
    bool rejected = false;
    try { function(); } catch (...) { rejected = true; }
    Require(rejected, "expected rejection");
}
int wmain(int argc, wchar_t** argv) {
    try {
        if (argc != 1) {
            Require(argc == 3 && std::wstring_view(argv[1]) == L"--isolated-journal",
                "expected explicit isolated-journal selector and fresh local root");
            tests::TrialPathChecks();
            tests::FreshTrialRoot root(argv[2]);
            init_apartment(apartment_type::multi_threaded);
            tests::NativeJournalChecks(&root);
            std::cout << "Isolated native journal/deferral fixtures passed; retained test root; NOT PSA/printing/SystemPolicy proof.\n";
            return 0;
        }
        init_apartment(apartment_type::multi_threaded);
        // An unpackaged process must not acquire another package's application data.
        Reject([] { (void)Root().get(); });
        Reject([] { (void)activation::JournalCache(); });
        tests::JournalChecks();
        tests::ReportChecks();
        tests::NativeJournalChecks();
        for (auto [arrival, expected] : {
            std::pair{99ull, DataAdmission::OnTime},
            std::pair{100ull, DataAdmission::Late},
            std::pair{101ull, DataAdmission::Late}}) {
            auto task = make_self<Task>();
            task->callbackDeadline = 100;
            auto clock = [arrival]() noexcept { return arrival; };
            Require(task->AdmitData(clock) == expected, "data admission respects activation deadline");
            Require(task->AdmitData(clock) == DataAdmission::Duplicate, "data admission has one owner");
            Require(!task->ClaimCallbackTimeout([]() noexcept { return 100ull; }),
                "watchdog cannot claim an admitted callback");
            Require(task->finalReason.load() == activation::Reason::Normal,
                "losing watchdog does not change data owner's outcome");
            Require(task->gate.ClaimFinish(true), "admitted data owns finalization");
        }
        {
            auto task = make_self<Task>();
            task->callbackDeadline = 100;
            Require(!task->ClaimCallbackTimeout([]() noexcept { return 99ull; }) &&
                task->ClaimCallbackTimeout([]() noexcept { return 100ull; }),
                "watchdog claims only at its deadline");
            Require(task->AdmitData([]() noexcept { return 100ull; }) == DataAdmission::Duplicate,
                "callback cannot claim a timed-out task");
            activation::observation::Context teardown;
            teardown.entry = activation::ObservationStamp();
            task->ObserveCancellation(teardown, activation::Reason::PostCompleteTeardown);
            Require(task->finalReason.load() == activation::Reason::CallbackDeadline,
                "rejected callback teardown cannot mask a reserved timeout");
        }
        {
            auto task = make_self<Task>();
            task->callbackDeadline = 100;
            Require(task->gate.ClaimFinish(false) &&
                task->AdmitData([]() noexcept { return 99ull; }) == DataAdmission::Duplicate,
                "callback cannot claim a finalized task");
        }
        tests::LifetimeChecks(get_module_lock());
        static_assert(!std::is_copy_constructible_v<activation::ModuleLifetime> &&
            !std::is_move_constructible_v<activation::ModuleLifetime>);
        auto baseline = static_cast<std::uint32_t>(get_module_lock());
        {
            activation::ModuleLifetime guard;
            Require(static_cast<std::uint32_t>(get_module_lock()) == baseline + 1, "real own-module guard");
        }
        Require(static_cast<std::uint32_t>(get_module_lock()) == baseline, "real own-module guard released");
        Reject([] {
            struct FailedTrace : activation::Trace {
                FailedTrace() { throw std::runtime_error("expected diagnostic state construction failure"); }
            };
            (void)std::make_shared<FailedTrace>();
        });
        Require(static_cast<std::uint32_t>(get_module_lock()) == baseline,
            "real diagnostic state construction unwind releases own-module lock");
        auto state = std::make_shared<activation::Trace>();
        auto pendingWriterState = state;
        std::weak_ptr<activation::Trace> weakState = state;
        state.reset();
        Require(!weakState.expired() && get_module_lock() &&
            static_cast<std::uint32_t>(get_module_lock()) == baseline + 1,
            "real diagnostic state remains module-locked after owner release before writer work");
        pendingWriterState.reset();
        Require(weakState.expired() && static_cast<std::uint32_t>(get_module_lock()) == baseline,
            "real diagnostic state final cleanup releases own-module lock");
        activation::Event event;
        event.point = activation::Point::PreJobFailure; event.error = 0x80070057u;
        activation::Identity identity; identity.value = L"Miyako.DesktopPdfIntegration_hjw4whvmzr08m!SaveAs";
        std::wstring activationId(32, L'c');
        auto diagnostic = activation::DiagnosticRecord(activationId, event, identity);
        Fields(diagnostic, {L"schema", L"version", L"activation", L"sequence", L"checkpoint", L"hresult",
            L"process", L"thread", L"tick_ms", L"job", L"identity_api", L"identity_status", L"identity_error",
            L"identity_validation_error", L"app_user_model_id"});
        Require(diagnostic.GetNamedString(L"schema") == L"4d-pdf-printer.activation-diagnostic" &&
            diagnostic.GetNamedString(L"checkpoint") == L"pre-job-failed" &&
            Integer(diagnostic, L"hresult") == 0x80070057u &&
            diagnostic.GetNamedString(L"identity_status") == L"available", "diagnostic shape/original error");
        identity.value.clear(); identity.error = APPMODEL_ERROR_NO_APPLICATION;
        diagnostic = activation::DiagnosticRecord(activationId, event, identity);
        Require(diagnostic.GetNamedString(L"identity_status") == L"unavailable" &&
            Integer(diagnostic, L"identity_error") == APPMODEL_ERROR_NO_APPLICATION &&
            diagnostic.GetNamedString(L"app_user_model_id").empty(), "explicit unavailable identity");
        identity.error = ERROR_ACCESS_DENIED;
        Require(activation::DiagnosticRecord(activationId, event, identity).GetNamedString(L"identity_status") == L"error",
            "explicit identity API failure");
        identity.error = 0;
        Reject([&] { activation::DiagnosticRecord(activationId, event, identity); });
        identity.validationError = static_cast<std::uint32_t>(E_INVALIDARG);
        Require(activation::DiagnosticRecord(activationId, event, identity).GetNamedString(L"identity_status") == L"invalid-response",
            "explicit invalid identity response");
        Reject([&] { activation::DiagnosticRecord(L"invalid", event, identity); });
        event.sequence = static_cast<std::uint32_t>(activation::EventLimit);
        Reject([&] { activation::DiagnosticRecord(activationId, event, identity); });
        event.sequence = 0; event.job.fill(L'a');
        Reject([&] { activation::DiagnosticRecord(activationId, event, identity); });
        std::string wire = R"({"schema":"4d-pdf-printer.worker-status","version":1,"worker_version":"0.1.0","result":"ok","exit_code":0,"stage":"complete","error":null,"document":null,"page":null,"documents":1,"pages_completed":1,"output_bytes":100,"output_published":true,"cleanup_complete":true})";
        Require(WorkerSuccess(wire, 0) == 100, "real WinRT worker success validation");
        auto escaped = wire;
        escaped.replace(escaped.find("\"schema\""), 8, "\"\\u0073chema\"");
        Require(WorkerSuccess(escaped, 0) == 100, "equivalent JSON key encoding");
        for (auto exit : {24ul, 71ul, 0xc0000005ul}) Reject([&] { WorkerSuccess(wire, exit); });
        for (auto key : {L"schema", L"version", L"worker_version", L"stage", L"error", L"document",
            L"page", L"documents", L"pages_completed", L"output_bytes", L"output_published", L"cleanup_complete"}) {
            auto r = Parse(wire);
            r.Remove(key);
            Reject([&] { WorkerSuccess(to_string(r.Stringify()), 0); });
        }
        auto r = Parse(wire); r.Insert(L"extra", JsonValue::CreateBooleanValue(true));
        Reject([&] { WorkerSuccess(to_string(r.Stringify()), 0); });
        r = Parse(wire); Text(r, L"result", L"info");
        Reject([&] { WorkerSuccess(to_string(r.Stringify()), 0); });
        r = Parse(wire); Number(r, L"output_bytes", 0);
        Reject([&] { WorkerSuccess(to_string(r.Stringify()), 0); });
        r = Parse(wire); r.Insert(L"cleanup_complete", JsonValue::CreateBooleanValue(false));
        Reject([&] { WorkerSuccess(to_string(r.Stringify()), 0); });
        Reject([] { Parse(R"({"v":01})"); });
        Reject([] { Parse(R"({"v":true,"v":false})"); });
        std::wstring id(32, L'a'), job(32, L'b');
        auto hostActivation = ParseHostActivation(L"/InvokerPRAID: SaveAs --mode Silent --job " + job);
        auto request = Record(job, Mode::Silent, L"request");
        Validate(request, hostActivation.id, hostActivation.mode, L"request");
        Reject([&] { Validate(Record(job, Mode::SaveAs, L"request"), hostActivation.id, hostActivation.mode, L"request"); });
        Reject([&] { Validate(Record(id, Mode::Silent, L"request"), hostActivation.id, hostActivation.mode, L"request"); });
        Reject([&] { ParseHostActivation(L"/InvokerPRAID: Silent --mode SaveAs --job " + job); });
        Reject([&] { ParseHostActivation(L"/InvokerPRAID: SaveAs --mode Silent --job " + job + L" --extra"); });
        auto registered = Record(id, Mode::Silent, L"registered");
        Text(registered, L"destination", L"C:\\Users\\example\\a.pdf");
        auto began = Now(); Number(registered, L"expires", began + 1);
        Number(registered, L"timeout", DefaultCompletionMs);
        auto submitted = Record(id, Mode::Silent, L"submitted");
        Number(submitted, L"began", began); Number(submitted, L"deadline", Deadline(began, DefaultCompletionMs));
        Require(SubmissionDeadline(submitted, registered, id) == began + DefaultCompletionMs, "submission timeline");
        Number(submitted, L"deadline", began + 2 * DefaultCompletionMs);
        Reject([&] { SubmissionDeadline(submitted, registered, id); });
        auto binding = Record(id, Mode::Silent, L"binding"); Text(binding, L"job", job);
        Require(BoundJob(binding, id) == job, "claim binding");
        Reject([&] { BoundJob(binding, job); });
        std::cout << "Native WinRT production record/status checks passed; NOT activation/rendering/printing proof.\n";
        return 0;
    } catch (std::exception const& error) {
        std::cerr << "Native fixture assertion: " << error.what() << '\n'; return 1;
    } catch (...) { Failure(L"native record/status test", to_hresult()); return 1; }
}
