#include "ActivationDiagnostics.h"
#include <atomic>
#include <mutex>
#include <winrt/Windows.ApplicationModel.Background.h>
#include <winrt/Windows.Devices.Printers.h>
#include <winrt/Windows.Graphics.Printing.Workflow.h>
#include <winrt/Windows.Security.Cryptography.Core.h>

using namespace pdf;
using namespace Windows::ApplicationModel;
using namespace Windows::ApplicationModel::Background;
using namespace Windows::Graphics::Printing::Workflow;

inline constexpr std::uint64_t CallbackWaitMs = 60ull * 60 * 1000;

enum class DataAdmission { OnTime, Late, Duplicate };

// Same bytes (UTF-8 BOM + compact JSON) and pending-then-rename protocol as Publish, written
// synchronously through the journal's Win32 path: the StorageFile round trip after CompleteJob
// delayed the journal seal 62-125 ms past the teardown cancel (0.1.0.7 device series).
inline void PublishNative(std::wstring const& path, std::wstring_view name, JsonObject const& record) {
    auto text = to_string(record.Stringify());
    JsonWire(text).Check();
    activation::JournalIo io;
    auto pending = path + L"\\pending-" + RandomId();
    io.Write(io.Create(pending), "\xEF\xBB\xBF" + text);
    io.Rename(pending, path + L"\\" + std::wstring(name));
}

struct Task : implements<Task, IBackgroundTask> {
private:
    std::shared_ptr<activation::Trace> const diagnosticOverride;
public:
    Task() = default;
    explicit Task(std::shared_ptr<activation::Trace> trace) : diagnosticOverride(std::move(trace)) {
        Require(diagnosticOverride != nullptr, "explicit task diagnostic override");
    }
    BackgroundTaskDeferral deferral{nullptr};
    IBackgroundTaskInstance instance{nullptr};
    PrintWorkflowVirtualPrinterSession session{nullptr};
    IAsyncOperation<FullTrustProcessLaunchResult> launch{nullptr};
    activation::Subscription<event_token> dataToken, cancelToken;
    std::mutex mutex;
    std::mutex callbackMutex;
    std::atomic<bool> canceled{false};
    std::atomic<std::uint64_t> callbackDeadline{0};
    activation::TaskGate gate;
    std::atomic<activation::Reason> finalReason{activation::Reason::Normal};
    std::shared_ptr<activation::Trace> diagnostics;
    void Trace(activation::Point point, hresult error = {}, std::wstring_view job = {}) noexcept {
        if (diagnostics) diagnostics->Add(point, error, job);
    }
    hstring GetRuntimeClassName() const { return L"DesktopPdfIntegration.Task"; }

    void ObserveCancellation(activation::observation::Context const& context,
        activation::Reason reason = activation::Reason::Canceled) noexcept {
        canceled = true;
        auto normal = activation::Reason::Normal;
        auto won = finalReason.compare_exchange_strong(normal, reason);
        if (won && diagnostics) diagnostics->Observe().SetReason(context, GetTickCount64(),
            static_cast<std::uint8_t>(reason));
        if (diagnostics) diagnostics->Cancel(GetTickCount64(), context, reason == activation::Reason::PostCompleteTeardown);
    }
    void ReleaseDeferral() noexcept {
        try { if (deferral) deferral.Complete(); }
        catch (...) { Failure(L"task deferral", to_hresult()); }
        deferral = nullptr;
        gate.Closed();
    }
    void DetachData() noexcept {
        try {
            std::optional<event_token> token;
            { std::scoped_lock lock(mutex); token = dataToken.Take(); }
            if (token) session.VirtualPrinterDataAvailable(*token);
        } catch (...) { Failure(L"unsubscribe data", to_hresult()); }
    }
    void DetachCancel() noexcept {
        try {
            std::optional<event_token> token;
            { std::scoped_lock lock(mutex); token = cancelToken.Take(); }
            if (token) instance.Canceled(*token);
        } catch (...) { Failure(L"unsubscribe cancellation", to_hresult()); }
    }
    fire_and_forget Finalize() {
        auto lifetime = get_strong();
        activation::FinalAttempt release([this]() noexcept { ReleaseDeferral(); });
        auto began = GetTickCount64();
        if (diagnostics) diagnostics->Observe().Began({began, GetCurrentThreadId()});
        DetachData();
        try {
            if (diagnostics) {
                auto reason = finalReason.load();
                diagnostics->Observe().Passed({GetTickCount64(), static_cast<std::uint8_t>(reason)});
                co_await diagnostics->Finish(reason, deferral != nullptr, began);
            }
            else Failure(L"journal unavailable", E_OUTOFMEMORY);
        } catch (...) { Failure(L"journal finalization", to_hresult()); }
        DetachCancel();
    }
    bool RecordFinish(activation::Reason reason, bool dataOwner, std::uint8_t caller, bool reserved = false) noexcept {
        activation::observation::Finish attempt;
        attempt.entry = activation::ObservationStamp(); attempt.caller = caller;
        attempt.requested = static_cast<std::uint8_t>(reason); attempt.owner = dataOwner;
        if (diagnostics) attempt = diagnostics->Observe().EnterFinish(attempt);
        auto normal = activation::Reason::Normal;
        if (reason != normal) {
            auto won = finalReason.compare_exchange_strong(normal, reason);
            attempt.cas = won ? 1 : 2;
            attempt.expected = static_cast<std::uint8_t>(normal);
            if (won && diagnostics) {
                activation::observation::Context context;
                context.origin = static_cast<std::uint8_t>(2 + caller);
                context.first = attempt.first; context.entry = attempt.entry;
                diagnostics->Observe().SetReason(context, GetTickCount64(), static_cast<std::uint8_t>(reason));
            }
        }
        auto elected = reserved || gate.ClaimFinish(dataOwner);
        attempt.gate = elected;
        if (diagnostics) diagnostics->Observe().FinishAttempt(attempt);
        if (reason == activation::Reason::CallbackDeadline) {
            Trace(activation::Point::CallbackDeadline, hresult{HRESULT_FROM_WIN32(ERROR_TIMEOUT)});
            Failure(L"data callback deadline", HRESULT_FROM_WIN32(ERROR_TIMEOUT));
        }
        return elected;
    }
    void StartFinalizer() noexcept {
        try { Finalize(); }
        catch (...) {
            Failure(L"finalizer scheduling", to_hresult());
            DetachData(); DetachCancel();
            ReleaseDeferral();
        }
    }
    void Finish(activation::Reason reason, bool dataOwner, std::uint8_t caller) noexcept {
        if (RecordFinish(reason, dataOwner, caller)) StartFinalizer();
    }
    void Run(IBackgroundTaskInstance const& task) {
        callbackDeadline = GetTickCount64() + CallbackWaitMs;
        try { diagnostics = diagnosticOverride ? diagnosticOverride : std::make_shared<activation::Trace>(); }
        catch (...) { Failure(L"activation diagnostics setup", to_hresult()); }
        Trace(activation::Point::RunEnter);
        try {
            instance = task; deferral = task.GetDeferral();
            Trace(activation::Point::DeferralAcquired);
            auto token = task.Canceled([weak = get_weak()](auto const&, auto const& reason) {
                    if (auto self = weak.get()) {
                        activation::observation::Context context;
                        context.entry = activation::ObservationStamp();
                        context.raw = static_cast<std::uint32_t>(reason);
                        bool teardown = false;
                        if (self->diagnostics) {
                            auto& observations = self->diagnostics->Observe();
                            auto complete = observations.ReadComplete();
                            auto sampled = activation::ObservationStamp();
                            context = observations.EnterCancel(context);
                            observations.CompleteCanceled(context, complete, sampled);
                            teardown = context.origin == 0 && complete.entry.state == 2;
                        }
                        auto chosen = teardown ? activation::Reason::PostCompleteTeardown : activation::Reason::Canceled;
                        self->Trace(activation::Point::Canceled);
                        self->ObserveCancellation(context, chosen);
                        self->Finish(chosen, false, 3);
                    }
                });
            bool installed;
            {
                std::scoped_lock lock(mutex);
                installed = cancelToken.Install(token, gate.Closing());
            }
            if (!installed) task.Canceled(token);
            Begin();
        } catch (...) {
            auto hr = to_hresult(); Trace(activation::Point::RunFailure, hr);
            Failure(L"task activation", hr); Finish(activation::Reason::ActivationError, false, 0);
        }
    }
    fire_and_forget Begin() {
        auto lifetime = get_strong();
        try {
            if (gate.Closing() || canceled) co_return;
            Trace(activation::Point::TriggerBefore);
            auto details = instance.TriggerDetails().as<PrintWorkflowVirtualPrinterTriggerDetails>();
            Trace(activation::Point::TriggerAcquired);
            Trace(activation::Point::SessionBefore);
            if (gate.Closing() || canceled) co_return;
            session = details.VirtualPrinterSession();
            auto token = session.VirtualPrinterDataAvailable(
                [self = get_strong()](auto const&, auto const& args) { self->Data(args); });
            bool installed;
            { std::scoped_lock lock(mutex); installed = dataToken.Install(token, gate.Closing()); }
            if (!installed) { session.VirtualPrinterDataAvailable(token); co_return; }
            if (gate.Closing() || canceled) co_return;
            Trace(activation::Point::SessionSubscribed);
            Trace(activation::Point::StartBefore);
            session.Start();
            auto deadline = callbackDeadline.load();
            Trace(activation::Point::StartReturned);
            while (gate.Waiting() && GetTickCount64() < deadline)
                co_await resume_after(std::chrono::seconds(1));
            if (ClaimCallbackTimeout([]() noexcept { return GetTickCount64(); }))
                StartFinalizer();
        } catch (...) {
            auto hr = to_hresult(); Trace(activation::Point::SessionFailure, hr);
            Failure(L"session start", hr); Finish(activation::Reason::SessionError, false, 2);
        }
    }
    template<typename Clock> DataAdmission AdmitData(Clock now) noexcept {
        std::scoped_lock lock(callbackMutex);
        auto arrival = now();
        if (!gate.ClaimData()) return DataAdmission::Duplicate;
        return arrival < callbackDeadline.load() ? DataAdmission::OnTime : DataAdmission::Late;
    }
    template<typename Clock> bool ClaimCallbackTimeout(Clock now) noexcept {
        std::scoped_lock lock(callbackMutex);
        if (now() < callbackDeadline.load() || !gate.ClaimFinish(false)) return false;
        return RecordFinish(activation::Reason::CallbackDeadline, false, 1, true);
    }
    fire_and_forget Data(PrintWorkflowVirtualPrinterDataAvailableEventArgs args) {
        auto lifetime = get_strong();
        auto admission = AdmitData([]() noexcept { return GetTickCount64(); });
        Trace(activation::Point::DataEnter);
        if (admission != DataAdmission::OnTime) {
            if (admission == DataAdmission::Late) {
                Trace(activation::Point::PreJobFailure, hresult{HRESULT_FROM_WIN32(ERROR_TIMEOUT)});
                Finish(activation::Reason::CallbackDeadline, false, 1);
                try { if (diagnostics) co_await diagnostics->FlushBeforeComplete(); }
                catch (...) { Failure(L"journal pre-complete flush", to_hresult()); }
            } else Trace(activation::Point::DuplicateData);
            auto owned = diagnostics && diagnostics->Observe().CompleteEnter(
                {activation::ObservationStamp(), static_cast<std::uint32_t>(PrintWorkflowSubmittedStatus::Failed)});
            try {
                args.CompleteJob(PrintWorkflowSubmittedStatus::Failed);
                if (diagnostics) diagnostics->Observe().CompleteReturn(owned, {activation::ObservationStamp(), {}});
            }
            catch (...) {
                auto hr = to_hresult();
                if (diagnostics) diagnostics->Observe().CompleteReturn(
                    owned, {activation::ObservationStamp(), static_cast<std::uint32_t>(hr.value)});
                Trace(activation::Point::CompleteFailure, hr);
                Failure(L"rejected callback completion", hr);
            }
            if (admission == DataAdmission::Late)
                Finish(activation::Reason::Normal, true, 4);
            co_return;
        }
        StorageFolder job{nullptr}, registrationFolder{nullptr};
        std::wstring id, registration, stage = L"metadata";
        Mode mode = Mode::SaveAs;
        bool commitStarted = false, published = false;
        auto status = PrintWorkflowSubmittedStatus::Failed;
        std::wstring outcome = L"failed";
        hresult primary{};
        try {
            id = RandomId();
            auto uri = session.Printer().PrinterUri().AbsoluteUri();
            Require(uri == L"desktop-pdf:save-as" || uri == L"desktop-pdf:silent", "unknown endpoint");
            mode = uri == L"desktop-pdf:save-as" ? Mode::SaveAs : Mode::Silent;
            Trace(activation::Point::EndpointChecked);
            Require(args.SourceContent().ContentType() == L"application/oxps", "OXPS required");
            Trace(activation::Point::ContentChecked);
            auto config = args.Configuration();
            Require(!config.SessionId().empty(), "missing session");
            auto timeout = DefaultCompletionMs, deadline = Deadline(Now(), timeout);
            Trace(activation::Point::ConfigurationChecked);
            if (mode == Mode::Silent) {
                registration = Registration(std::wstring_view(config.JobTitle()));
                Trace(activation::Point::SelectorChecked);
                registrationFolder = co_await Folder(L"Registrations", registration);
                auto registered = co_await Read(registrationFolder, L"registered.json");
                RegisteredRecord(registered, registration);
                Require(!(co_await Exists(registrationFolder, L"cancel.json")), "registration canceled");
                Trace(activation::Point::RegistrationChecked);
                auto submitted = co_await Read(registrationFolder, L"submitted.json");
                timeout = Integer(registered, L"timeout");
                deadline = SubmissionDeadline(submitted, registered, registration);
                auto now = Now();
                Require(deadline > now && deadline - now <= timeout, "submission budget expired/invalid");
                Trace(activation::Point::SubmissionChecked);
            }
            Trace(activation::Point::MetadataValidated);
            job = co_await Folder(L"Jobs", id, true);
            Trace(activation::Point::JobCreated, {}, id);
            if (mode == Mode::Silent) {
                auto claim = co_await registrationFolder.CreateFolderAsync(L"claim", CreationCollisionOption::FailIfExists);
                auto binding = Record(registration, mode, L"binding"); Text(binding, L"job", id);
                co_await Publish(claim, L"binding.json", binding);
            }
            auto tickEnd = GetTickCount64() + Remaining(Now(), deadline, timeout);
            activation::observation::StopSample stopSample;
            auto stop = [&] {
                return stopSample.Evaluate([&] { return static_cast<bool>(canceled); },
                    [&] { return Expired(Now(), deadline); }, [&] { return GetTickCount64() >= tickEnd; });
            };
            StorageFile target{nullptr};
            std::wstring destination;
            if (mode == Mode::SaveAs) {
                stage = L"system target";
                target = co_await args.GetTargetFileAsync();
                Require(target != nullptr && _wcsicmp(target.FileType().c_str(), L".pdf") == 0 && !target.Path().empty(),
                    "local PDF target required");
                Require(LocalProvider(target.Provider()), "cloud/network target provider unsupported");
                destination = std::wstring(target.Path());
            } else {
                auto registered = co_await Read(registrationFolder, L"registered.json");
                RegisteredRecord(registered, registration);
                destination = std::wstring(registered.GetNamedString(L"destination"));
                Require(!(co_await Exists(registrationFolder, L"cancel.json")), "canceled before capture");
            }
            stage = L"capture";
            auto source = co_await job.CreateFileAsync(L"source.partial", CreationCollisionOption::FailIfExists);
            auto input = args.SourceContent().GetInputStream();
            auto output = co_await source.OpenAsync(FileAccessMode::ReadWrite);
            auto captureEnd = GetTickCount64() + 90000;
            auto bytes = co_await Copy(input, output, [&] { return stop() || GetTickCount64() >= captureEnd; });
            input.Close(); output.Close();
            co_await source.RenameAsync(L"source.oxps", NameCollisionOption::FailIfExists);
            auto request = Record(id, mode, L"request");
            Text(request, L"session", config.SessionId()); Text(request, L"registration", registration);
            Text(request, L"destination", destination); Number(request, L"deadline", deadline);
            Number(request, L"timeout", timeout); Number(request, L"sourceBytes", bytes);
            co_await Publish(job, L"request.json", request);
            if (stop()) throw hresult_canceled();
            stage = L"fixed full-trust launch";
            launch = FullTrustProcessLauncher::LaunchFullTrustProcessForCurrentAppWithArgumentsAsync(
                L"--mode " + hstring(Name(mode)) + L" --job " + hstring(id));
            auto launchEnd = GetTickCount64() + 15000;
            while (launch.Status() == AsyncStatus::Started && !stop() && GetTickCount64() < launchEnd)
                co_await resume_after(std::chrono::milliseconds(25));
            auto selectingStatus = launch.Status();
            if (selectingStatus == AsyncStatus::Started) {
                auto guard = activation::ObservationStamp();
                bool owned = false;
                if (diagnostics) owned = diagnostics->Observe().ApiEntry(2, {activation::ObservationStamp(), {}, 0, guard});
                try {
                    launch.Cancel();
                    if (diagnostics) diagnostics->Observe().ApiReturn(2, owned, {activation::ObservationStamp(), {}});
                } catch (...) {
                    auto hr = to_hresult();
                    if (diagnostics) diagnostics->Observe().ApiReturn(2, owned,
                        {activation::ObservationStamp(), static_cast<std::uint32_t>(hr.value)});
                    throw;
                }
                throw hresult_error(HRESULT_FROM_WIN32(ERROR_TIMEOUT), L"launch pending; late launch remains possible");
            }
            auto result = launch.GetResults();
            Require(result.LaunchResult() == FullTrustLaunchResult::Success, "fixed host launch failed");
            stage = L"host/serialization/worker";
            bool cancelSent = false;
            auto cleanupEnd = std::uint64_t{0};
            while (!(co_await Exists(job, L"result.json"))) {
                bool regCanceled = registrationFolder && (co_await Exists(registrationFolder, L"cancel.json"));
                if (stop() || regCanceled) {
                    activation::observation::Context context;
                    context.origin = 1; context.entry = activation::ObservationStamp();
                    context.evaluated = static_cast<std::uint8_t>(stopSample.evaluated | 8);
                    context.values = static_cast<std::uint8_t>(stopSample.values | (regCanceled ? 8 : 0));
                    if (diagnostics) context = diagnostics->Observe().EnterCancel(context);
                    ObserveCancellation(context);
                    if (!cancelSent) {
                        co_await Publish(job, L"cancel.json", Record(id, mode, L"cancel"));
                        cancelSent = true; cleanupEnd = GetTickCount64() + 5000;
                    }
                    if (GetTickCount64() >= cleanupEnd) throw hresult_canceled();
                }
                if (mode == Mode::SaveAs && !commitStarted && !cancelSent && (co_await Exists(job, L"ready.json"))) {
                    stage = L"interactive transaction";
                    auto ready = co_await Read(job, L"ready.json");
                    Validate(ready, id, mode, L"ready");
                    Fields(ready, {L"schema", L"version", L"id", L"mode", L"kind", L"bytes", L"sha256"});
                    auto pdf = co_await job.GetFileAsync(L"worker.pdf");
                    auto stream = co_await pdf.OpenReadAsync();
                    auto transaction = co_await target.OpenTransactedWriteAsync();
                    auto hash = Windows::Security::Cryptography::Core::HashAlgorithmProvider::OpenAlgorithm(L"SHA256").CreateHash();
                    transaction.Stream().Size(0);
                    auto count = co_await Copy(stream, transaction.Stream(), stop,
                        [&](IBuffer const& buffer) { hash.Append(buffer); });
                    stream.Close();
                    Require(count == Integer(ready, L"bytes") &&
                        Windows::Security::Cryptography::CryptographicBuffer::EncodeToHexString(hash.GetValueAndReset()) ==
                        ready.GetNamedString(L"sha256"), "staged PDF mismatch");
                    transaction.Stream().Size(count);
                    if (stop()) throw hresult_canceled();
                    auto intent = Record(id, mode, L"publish-intent");
                    Number(intent, L"bytes", count); Text(intent, L"sha256", ready.GetNamedString(L"sha256"));
                    co_await Publish(job, L"publish-intent.json", intent);
                    if (stop()) throw hresult_canceled();
                    commitStarted = true;
                    co_await transaction.CommitAsync();
                    transaction.Stream().Close(); transaction.Close();
                    auto publication = Record(id, mode, L"published");
                    Number(publication, L"bytes", count); Text(publication, L"sha256", ready.GetNamedString(L"sha256"));
                    co_await Publish(job, L"publication.json", publication);
                    published = true;
                }
                co_await resume_after(std::chrono::milliseconds(25));
            }
            auto terminal = co_await Read(job, L"result.json");
            Validate(terminal, id, mode, L"result");
            outcome = std::wstring(terminal.GetNamedString(L"outcome"));
            if (outcome == L"published") {
                Fields(terminal, {L"schema", L"version", L"id", L"mode", L"kind", L"outcome", L"stage", L"bytes", L"sha256"});
                auto publication = co_await Read(job, L"publication.json");
                Validate(publication, id, mode, L"published");
                Require(terminal.GetNamedString(L"stage") == L"complete", "incomplete host outcome");
                if (mode == Mode::SaveAs) {
                    Fields(publication, {L"schema", L"version", L"id", L"mode", L"kind", L"bytes", L"sha256"});
                    Require(Integer(publication, L"bytes") == Integer(terminal, L"bytes") &&
                        publication.GetNamedString(L"sha256") == terminal.GetNamedString(L"sha256"), "publication result mismatch");
                } else Fields(publication, {L"schema", L"version", L"id", L"mode", L"kind"});
                published = true; status = PrintWorkflowSubmittedStatus::Succeeded; outcome = L"succeeded";
            } else {
                Fields(terminal, {L"schema", L"version", L"id", L"mode", L"kind", L"outcome", L"stage", L"hresult"});
                Require(outcome == L"failed" || outcome == L"indeterminate" ||
                    outcome == L"canceled-or-expired", "invalid host outcome");
                auto error = Integer(terminal, L"hresult");
                Require(error <= 0xffffffffull, "invalid host HRESULT");
                primary = hresult{static_cast<std::int32_t>(static_cast<std::uint32_t>(error))};
                Require(primary.value < 0, "success HRESULT on failed host result");
                stage = std::wstring(terminal.GetNamedString(L"stage"));
                if (outcome == L"canceled-or-expired") status = PrintWorkflowSubmittedStatus::Canceled;
            }
        } catch (...) {
            primary = to_hresult();
            Trace(job ? activation::Point::DataFailure : activation::Point::PreJobFailure, primary);
            Failure(stage.c_str(), primary);
            outcome = commitStarted || published ? L"indeterminate" :
                canceled || primary == hresult_canceled().code() ? L"canceled-or-expired" : L"failed";
            status = outcome == L"canceled-or-expired" ? PrintWorkflowSubmittedStatus::Canceled : PrintWorkflowSubmittedStatus::Failed;
        }
        if (primary.value < 0 && job) {
            try {
                if (!(co_await Exists(job, L"cancel.json")))
                    co_await Publish(job, L"cancel.json", Record(id, mode, L"cancel"));
                if (commitStarted && !(co_await Exists(job, L"publication.json")))
                    co_await Publish(job, L"publication-unknown.json", Record(id, mode, L"publication-unknown"));
                if (mode == Mode::Silent && (co_await Exists(job, L"publish-intent.json"))) outcome = L"indeterminate";
            } catch (...) { Failure(L"failure record", to_hresult()); }
        }
        if (outcome == L"indeterminate") status = PrintWorkflowSubmittedStatus::Failed;
        bool completeOwned = false;
        try {
            Trace(activation::Point::CompleteBefore);
            try { if (diagnostics) co_await diagnostics->FlushBeforeComplete(); }
            catch (...) { Failure(L"journal pre-complete flush", to_hresult()); }
            if (diagnostics) completeOwned = diagnostics->Observe().CompleteEnter(
                {activation::ObservationStamp(), static_cast<std::uint32_t>(status)});
            args.CompleteJob(status);
            if (diagnostics) diagnostics->Observe().CompleteReturn(completeOwned, {activation::ObservationStamp(), {}});
            Trace(activation::Point::CompleteReturned);
        } catch (...) {
            primary = to_hresult();
            if (diagnostics) diagnostics->Observe().CompleteReturn(
                completeOwned, {activation::ObservationStamp(), static_cast<std::uint32_t>(primary.value)});
            Trace(activation::Point::CompleteFailure, primary);
            Failure(L"CompleteJob", primary);
            stage = L"CompleteJob";
            outcome = published || commitStarted || outcome == L"indeterminate" ? L"saved-or-unknown-acknowledgement" : L"completion-failed";
        }
        if (job) {
            try {
                auto completion = Record(id, mode, L"completion");
                Text(completion, L"outcome", outcome); Text(completion, L"stage", stage);
                Number(completion, L"hresult", static_cast<std::uint32_t>(primary.value));
                PublishNative(std::wstring(job.Path()), L"completion.json", completion);
            } catch (...) { Failure(L"completion record", to_hresult()); }
        }
        Finish(activation::Reason::Normal, true, 4);
    }
};
struct Factory : implements<Factory, IActivationFactory> {
    IInspectable ActivateInstance() { return make<Task>(); }
};
extern "C" HRESULT __stdcall DllGetActivationFactory(void* name, void** factory) noexcept {
    try {
        *factory = nullptr; hstring className; copy_from_abi(className, name);
        if (className != L"DesktopPdfIntegration.Task") return CLASS_E_CLASSNOTAVAILABLE;
        *factory = detach_abi(make<Factory>()); return S_OK;
    } catch (...) { return to_hresult(); }
}
extern "C" HRESULT __stdcall DllCanUnloadNow() { return get_module_lock() ? S_FALSE : S_OK; }
