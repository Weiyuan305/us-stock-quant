# Desktop Onboarding Navigation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add explicit, server-gated previous/next navigation to the Northstar macOS onboarding flow and ship the corrected Apple Silicon DMG.

**Architecture:** Keep `DesktopOnboardingState.current_step` as the authoritative first incomplete server gate and introduce a separate frontend-only `activeStep` for browsing completed steps. Put all navigation rules in pure functions in `onboardingModel.ts`; the page renders a sticky footer and clickable completed step tabs without changing backend completion semantics.

**Tech Stack:** React 19, TypeScript 7, Vitest/Testing Library, Tauri 2, Python/FastAPI Core, macOS Apple Silicon packaging scripts.

## Global Constraints

- The server remains the only source of truth for profile, provider, terms, bootstrap, and completion readiness.
- Users may visit only the current server gate or completed earlier steps; no skip or demo path is added.
- OpenAI-compatible model configuration is optional and never contributes a provider blocker.
- Unsaved secret text is not cached when a step unmounts.
- Navigation must be keyboard accessible and expose current/disabled state to assistive technology.
- The final artifact is `Northstar-0.2.0-arm64.dmg` for macOS Apple Silicon.

---

### Task 1: Pure onboarding navigation model

**Files:**
- Modify: `frontend/src/features/onboarding/onboardingModel.ts`
- Test: `frontend/src/features/onboarding/onboardingModel.test.ts`

**Interfaces:**
- Consumes: `DesktopOnboardingState`, `DesktopOnboardingStep`.
- Produces: `OnboardingViewStep`, `initialOnboardingView(state)`, `previousOnboardingStep(step)`, `nextOnboardingStep(step)`, `stepIsComplete(state, step)`, `mayVisitStep(state, step)`, and `onboardingBlockerCopy(state, step)`.

- [ ] **Step 1: Write failing pure-function tests**

```ts
it("separates the active view from the first incomplete server gate", () => {
  expect(initialOnboardingView({ ...state, current_step: "complete" })).toBe("bootstrap");
  expect(previousOnboardingStep("terms")).toBe("providers");
  expect(nextOnboardingStep("providers")).toBe("terms");
});

it("allows completed steps but never a future step", () => {
  expect(mayVisitStep(state, "profile")).toBe(true);
  expect(mayVisitStep(state, "terms")).toBe(true);
  expect(mayVisitStep(state, "bootstrap")).toBe(false);
});

it("reports only required provider blockers", () => {
  expect(onboardingBlockerCopy(providerState, "providers")).toBe("还需验证 2 个必需数据源");
});
```

- [ ] **Step 2: Run the model test and verify RED**

Run: `cd frontend && npm test -- --run src/features/onboarding/onboardingModel.test.ts`

Expected: FAIL because the new navigation functions do not exist.

- [ ] **Step 3: Implement the minimal pure model**

```ts
export type OnboardingViewStep = Exclude<DesktopOnboardingStep, "complete">;

export function initialOnboardingView(state: DesktopOnboardingState): OnboardingViewStep {
  return state.current_step === "complete" ? "bootstrap" : state.current_step;
}

export function previousOnboardingStep(step: OnboardingViewStep): OnboardingViewStep | null {
  const index = onboardingSteps.indexOf(step);
  return index > 0 ? onboardingSteps[index - 1] : null;
}

export function nextOnboardingStep(step: OnboardingViewStep): OnboardingViewStep | null {
  const index = onboardingSteps.indexOf(step);
  return index < onboardingSteps.length - 1 ? onboardingSteps[index + 1] : null;
}
```

Add a readiness map for `stepIsComplete`, retain index-based `mayVisitStep`, and derive safe Chinese blocker copy only from structured blocker codes.

- [ ] **Step 4: Run the model test and verify GREEN**

Run: `cd frontend && npm test -- --run src/features/onboarding/onboardingModel.test.ts`

Expected: all onboarding model tests pass.

- [ ] **Step 5: Commit the model**

```bash
git add frontend/src/features/onboarding/onboardingModel.ts frontend/src/features/onboarding/onboardingModel.test.ts
git commit -m "feat: model gated onboarding navigation"
```

### Task 2: Page navigation, sticky controls, and accessibility

**Files:**
- Modify: `frontend/src/features/onboarding/OnboardingPage.tsx`
- Modify: `frontend/src/styles/onboarding.css`
- Test: `frontend/src/features/onboarding/OnboardingPage.test.tsx`

**Interfaces:**
- Consumes: all pure navigation helpers from Task 1 and the existing `refresh()` server state.
- Produces: local `activeStep`, top step buttons, `初始化导航`, previous/next buttons, blocker status, and explicit final `onComplete()` action.

- [ ] **Step 1: Write failing component tests**

```tsx
it("moves backward and forward only through unlocked steps", async () => {
  render(<OnboardingPage api={api} initial={termsState} onComplete={onComplete} />);
  await userEvent.click(screen.getByRole("button", { name: "上一步" }));
  expect(screen.getByRole("heading", { name: "数据源" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "下一步：官方条款" }));
  expect(screen.getByRole("heading", { name: "官方条款" })).toBeVisible();
});

it("keeps next disabled and explains unresolved required providers", async () => {
  render(<OnboardingPage api={api} initial={providersBlockedState} onComplete={vi.fn()} />);
  expect(screen.getByRole("button", { name: "下一步：官方条款" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("还需验证 2 个必需数据源");
});

it("enters Northstar only after the explicit final action", async () => {
  render(<OnboardingPage api={api} initial={completeState} onComplete={onComplete} />);
  expect(onComplete).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "进入 Northstar" }));
  expect(onComplete).toHaveBeenCalledTimes(1);
});
```

Also assert completed top tabs are buttons, future tabs are disabled, and optional model absence does not alter the provider blocker count.

- [ ] **Step 2: Run the page test and verify RED**

Run: `cd frontend && npm test -- --run src/features/onboarding/OnboardingPage.test.tsx`

Expected: FAIL because navigation buttons and independent active view state are absent.

- [ ] **Step 3: Add `activeStep` and gated navigation**

```tsx
const [activeStep, setActiveStep] = useState<OnboardingViewStep>(() => initialOnboardingView(initial));

const applyServerState = (next: DesktopOnboardingState) => {
  setState(next);
  setActiveStep((current) => mayVisitStep(next, current) ? current : initialOnboardingView(next));
};
```

Render page sections from `activeStep`, keep provider and terms refreshes on the current view, and advance profile only after its explicit “保存并继续”. Call `onComplete` only from the final button.

- [ ] **Step 4: Render accessible top tabs and sticky footer**

```tsx
<button
  type="button"
  aria-current={activeStep === step ? "step" : undefined}
  disabled={!mayVisitStep(state, step)}
  onClick={() => setActiveStep(step)}
>
  {stepCopy[step]}
</button>
```

Add `<nav aria-label="初始化导航">` with previous/status/next controls. Use `position: sticky`, a solid background, border, and a one-column mobile layout so it remains usable at the end of the long data-source list.

- [ ] **Step 5: Run focused tests and verify GREEN**

Run: `cd frontend && npm test -- --run src/features/onboarding/onboardingModel.test.ts src/features/onboarding/OnboardingPage.test.tsx`

Expected: all onboarding tests pass.

- [ ] **Step 6: Run frontend regression gates**

Run: `cd frontend && npm test -- --run && npm run typecheck && npm run build`

Expected: 47 test files pass, TypeScript exits 0, Vite build exits 0.

- [ ] **Step 7: Commit the page behavior**

```bash
git add frontend/src/features/onboarding/OnboardingPage.tsx frontend/src/features/onboarding/OnboardingPage.test.tsx frontend/src/styles/onboarding.css
git commit -m "feat: add gated onboarding step navigation"
```

### Task 3: Desktop package and mounted-DMG acceptance

**Files:**
- Verify: `scripts/build-macos-desktop.sh`
- Verify: `scripts/verify-macos-desktop.sh`
- Verify: `scripts/desktop-acceptance.sh`
- Produce: `dist/Northstar-0.2.0-arm64.dmg`
- Produce: `dist/Northstar-0.2.0-arm64.dmg.sha256`
- Produce: `dist/Northstar-0.2.0-manifest.json`

**Interfaces:**
- Consumes: clean committed frontend navigation and the existing bundled Core/Agent resources.
- Produces: signed ad-hoc Apple Silicon `.app`, DMG, checksum, manifest, and sanitized acceptance evidence.

- [ ] **Step 1: Run desktop and relevant Core gates**

```bash
cargo test --manifest-path frontend/src-tauri/Cargo.toml
cargo clippy --manifest-path frontend/src-tauri/Cargo.toml --all-targets -- -D warnings
backend/.venv/bin/pytest -q backend/tests/scripts/test_cli_desktop_serve.py backend/tests/api/test_desktop_onboarding_endpoints.py
node scripts/verify-no-secret.mjs
git diff --check
```

Expected: all commands exit 0 and the secret scan prints `No provider secrets found.`

- [ ] **Step 2: Build the clean DMG**

Run: `make desktop-build`

Expected: `dist/Northstar-0.2.0-arm64.dmg` is regenerated and the manifest commit equals `git rev-parse HEAD`.

- [ ] **Step 3: Verify and accept the packaged artifact**

```bash
make desktop-verify
make desktop-acceptance
```

Expected: architecture, signature, DMG checksum, Core/Agent self-tests, authenticated random-port Core health, and native WebView render all pass.

- [ ] **Step 4: Perform real WebView navigation acceptance**

Open the bundled app from the generated artifact, verify that the data-source step shows the sticky navigation footer, click “上一步” to reach profile, click “下一步：数据源” to return, confirm future top tabs remain disabled until server readiness, and do not enter or transmit any real credential during this UI-only check.

- [ ] **Step 5: Record final artifact identity**

```bash
shasum -a 256 dist/Northstar-0.2.0-arm64.dmg
git status --short
git rev-parse HEAD
```

Expected: checksum matches both `.sha256` and manifest, the worktree is clean, and no Northstar processes remain after acceptance.
