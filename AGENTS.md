# AGENTS.md

> Repository guide for coding agents and new engineers. Generated from repo analysis.

---

## 1. Repo Overview

- **Project**: QuantConnect LEAN Algorithmic Trading Engine
- **One-liner**: Open-source, event-driven algorithmic trading engine supporting backtesting and live trading across multiple asset classes and brokerages.
- **Problem / Users**: Enables quant developers to write, backtest, optimize, and live-trade algorithmic strategies in C# or Python. Used via QuantConnect cloud or self-hosted.
- **Repo type**: Monolithic .NET solution (single solution, ~23 projects). Not a monorepo in the JS/Go sense — all projects are C# class libraries or executables within one `QuantConnect.Lean.sln`.
- **Primary tech stack**:
  - **Language**: C# (.NET 10, `net10.0` target framework) with Python algorithm support via PythonNet
  - **Build**: `dotnet build` / MSBuild via `.sln` and `.csproj` files
  - **Test framework**: NUnit 4.x (`NUnit3TestAdapter`)
  - **CI**: GitHub Actions (runs inside `quantconnect/lean:foundation` Docker container)
  - **Containerization**: Docker (multi-stage: foundation image + app image)
  - **Package management**: NuGet (packages restored via `dotnet restore`)

---

## 2. High-Level Architecture

LEAN is a modular, event-driven engine with pluggable components:

```
                    ┌─────────────┐
                    │  Launcher   │  ← Entry point (selects algo, env)
                    └──────┬──────┘
                           │
                    ┌──────▼──────┐
                    │   Engine    │  ← Core orchestrator
                    └──────┬──────┘
                           │
         ┌─────────────────┼─────────────────┐
         │                 │                 │
   ┌─────▼─────┐   ┌──────▼──────┐   ┌──────▼──────┐
   │ DataFeeds  │   │ Transaction │   │  Results    │
   │            │   │  Handler    │   │  Handler    │
   └────────────┘   └─────────────┘   └─────────────┘
         │                 │
   ┌─────▼─────┐   ┌──────▼──────┐
   │ Algorithm  │   │ Brokerage   │
   │ (User Code)│   │ (IB, Alpaca,│
   │            │   │  Binance...)│
   └────────────┘   └─────────────┘
```

### Key modules and their roles:
- **Common** (`QuantConnect.Common`): Shared types, interfaces, data models, securities framework. The foundation everything depends on.
- **Engine** (`QuantConnect.Lean.Engine`): Core trading engine — data feeds, transaction handling, result reporting, real-time scheduling, setup handlers.
- **Algorithm** (`QuantConnect.Algorithm`): Base `QCAlgorithm` class that users extend. Contains framework for indicators, trading, history, universe selection, plotting.
- **Algorithm.Framework**: Algorithm Framework module system (Alpha, Execution, Portfolio, Risk, Selection models).
- **Algorithm.CSharp**: ~800 example/regression C# algorithms.
- **Algorithm.Python**: ~430 example/regression Python algorithms.
- **Brokerages**: Brokerage base classes and paper trading implementation. Real brokerage integrations (IB, Alpaca, etc.) live in separate repos loaded as NuGet packages.
- **Indicators**: 160+ technical indicators (SMA, EMA, RSI, MACD, Bollinger, etc.).
- **Launcher**: Main executable entry point — reads `config.json`, bootstraps the engine.
- **AlgorithmFactory**: Loads and instantiates algorithm classes (C# or Python).
- **Data**: Sample market data in LEAN's flat-file CSV/ZIP format.
- **Optimizer / Optimizer.Launcher**: Parameter optimization framework.
- **Report**: Post-backtest report generation with charts/metrics.
- **Research**: Jupyter notebook support (`QuantBook`).
- **ToolBox**: Data conversion utilities (Kaiko, AlgoSeek, etc.), random data generation.
- **Configuration**: Config parsing (`Config.cs`) from JSON and CLI args.
- **Api**: QuantConnect cloud API client.
- **Logging / Messaging / Queues / Compression**: Infrastructure utilities.

### Main execution flow:
1. `Launcher/Program.cs` → parses CLI args via `LeanArgumentParser` → calls `Initializer.Start()`
2. `Initializer.GetSystemHandlers()` loads: IApi, IMessagingHandler, IJobQueueHandler, ILeanManager
3. `Initializer.GetAlgorithmHandlers()` loads: ISetupHandler, IDataFeed, IResultHandler, ITransactionHandler, IRealTimeHandler
4. `AlgorithmFactory/Loader.cs` dynamically loads the user algorithm (C# DLL or Python script)
5. `Engine.Run()` → `AlgorithmManager` executes algorithm lifecycle
6. Data flows through `DataManager` → `DataFeed` → algorithm `OnData(Slice)`
7. Orders processed by `TransactionHandler` → `Brokerage`
8. Results collected by `ResultHandler` → cleanup via handler disposal

### Data flow:
- **Backtesting**: File system → DataFeed → Algorithm (OnData) → TransactionHandler → ResultHandler
- **Live trading**: Brokerage/DataQueue → DataFeed → Algorithm → BrokerageTransactionHandler → Brokerage API

---

## 3. Directory Map

| Directory | Purpose |
|---|---|
| `Algorithm/` | Base `QCAlgorithm` class — core algorithm API (trading, indicators, history, etc.) |
| `Algorithm.CSharp/` | ~800 C# example and regression test algorithms |
| `Algorithm.Framework/` | Algorithm Framework: Alpha, Execution, Portfolio, Risk, Selection models |
| `Algorithm.Python/` | ~430 Python example and regression test algorithms |
| `AlgorithmFactory/` | Algorithm loading/instantiation (C# DLL and Python file loading) |
| `Api/` | QuantConnect cloud API client |
| `Brokerages/` | Brokerage base classes, paper brokerage, WebSocket infrastructure |
| `Common/` | **Core library** — interfaces, data types, securities, orders, markets (~89 files at root + many subdirectories) |
| `Common/Data/` | Data model types: `BaseData`, `TradeBar`, `QuoteBar`, `Tick`, subscriptions |
| `Common/Interfaces/` | Key interfaces: `IAlgorithm`, `IBrokerage`, `IDataFeed`, etc. |
| `Common/Securities/` | Security types, models, margin, fees, slippage, market hours |
| `Common/Orders/` | Order types, fills, fees |
| `Compression/` | Zip/compression utilities |
| `Configuration/` | Config file parsing, CLI argument handling |
| `Data/` | Sample market data (equity, forex, crypto, futures, options, etc.) in flat-file format |
| `Documentation/` | Architecture diagrams (JPG/PNG) |
| `DownloaderDataProvider/` | Data download launcher |
| `Engine/` | **Core engine**: `DataFeeds/`, `TransactionHandlers/`, `Results/`, `RealTime/`, `Setup/`, `Storage/`, `HistoricalData/` |
| `Indicators/` | 160+ technical indicators |
| `Launcher/` | **Main entry point**: `Program.cs`, `config.json` |
| `LocalPackages/` | Local NuGet package source |
| `Logging/` | Log handlers (console, file, composite) |
| `Messaging/` | Messaging handler implementations |
| `Optimizer/` | Optimization engine (grid search, Euler, etc.) |
| `Optimizer.Launcher/` | Optimizer entry point |
| `Queues/` | Job queue implementations |
| `Report/` | Backtest report generator |
| `Research/` | Jupyter/QuantBook support |
| `Tests/` | **All tests** — mirrors the project structure (see below) |
| `ToolBox/` | Data conversion and generation tools |
| `.github/workflows/` | CI/CD workflows |
| `.vscode/` | VS Code config (launch, tasks, settings) |
| `.devcontainer/` | Dev container config for VS Code remote containers |

### Tests structure (`Tests/`):
Tests mirror project structure with subdirectories:
- `Tests/Algorithm/` — Algorithm tests
- `Tests/Brokerages/` — Brokerage tests
- `Tests/Common/` — Common library tests
- `Tests/Engine/` — Engine tests
- `Tests/Indicators/` — Indicator tests
- `Tests/RegressionAlgorithms/` — Regression algorithm definitions
- `Tests/RegressionTests.cs` — Regression test runner (runs full backtests and validates statistics)
- `Tests/Python/` — Python-specific tests
- `Tests/TestData/` — Test fixtures and data files

---

## 4. How to Work in This Repo

### Prerequisites
- [.NET 10 SDK](https://dotnet.microsoft.com/en-us/download/dotnet/10.0)
- (Optional) [Python 3.11](https://www.python.org/downloads/) for Python algorithm support
- (Optional) [Docker](https://docs.docker.com/get-docker/) for container-based development

### Build
```bash
# Build entire solution (Debug)
dotnet build QuantConnect.Lean.sln

# Build in Release mode (as CI does)
dotnet build /p:Configuration=Release /v:quiet /p:WarningLevel=1 QuantConnect.Lean.sln

# Clean
dotnet clean QuantConnect.Lean.sln
```

### Run
```bash
# Run the engine (backtest by default, per config.json)
cd Launcher/bin/Debug
dotnet QuantConnect.Lean.Launcher.dll

# Or with explicit config
dotnet QuantConnect.Lean.Launcher.dll --config path/to/config.json
```

### Configure which algorithm to run
Edit `Launcher/config.json`:
```json
{
  "algorithm-type-name": "BasicTemplateFrameworkAlgorithm",
  "algorithm-language": "CSharp",
  "algorithm-location": "QuantConnect.Algorithm.CSharp.dll"
}
```
For Python:
```json
{
  "algorithm-type-name": "BasicTemplateFrameworkAlgorithm",
  "algorithm-language": "Python",
  "algorithm-location": "../../../Algorithm.Python/BasicTemplateFrameworkAlgorithm.py"
}
```

### Tests
```bash
# Run all tests (excluding CI-excluded categories)
dotnet test ./Tests/QuantConnect.Tests.csproj

# Run tests with CI-like filter
dotnet test ./Tests/bin/Release/QuantConnect.Tests.dll --filter "TestCategory!=TravisExclude&TestCategory!=ResearchRegressionTests"

# Run only regression tests
dotnet test ./Tests/bin/Release/QuantConnect.Tests.dll --filter "TestCategory=RegressionTests"

# Run a specific test
dotnet test ./Tests/QuantConnect.Tests.csproj --filter "FullyQualifiedName~MyTestName"
```

### Python syntax check (mypy)
```bash
pip install quantconnect-stubs types-requests mypy
python run_syntax_check.py
```

### VS Code tasks (from `.vscode/tasks.json`):
- **Ctrl+Shift+B** → `build` (default build task)
- `rebuild` — full non-incremental rebuild
- `clean` — clean all build output
- `test` — run tests (requires prior build)
- `start research` — launch Jupyter research environment

### VS Code launch configs (from `.vscode/launch.json`):
- **Launch LEAN** — build + run engine with C# debugging
- **Run Tests** — build + run tests with filter
- **Attach to Python** — attach debugger to Python algorithm via DebugPy (port 5678)

---

## 5. Configuration & Environment

### Primary config file
`Launcher/config.json` — the central configuration file. Key sections:

| Config key | Purpose |
|---|---|
| `environment` | `"backtesting"` or `"live-*"` — selects handler set |
| `algorithm-type-name` | Class name of algorithm to run |
| `algorithm-language` | `"CSharp"` or `"Python"` |
| `algorithm-location` | Path to DLL or `.py` file |
| `data-folder` | Path to market data directory |
| `log-handler` | Logging implementation class |
| `data-provider` | Data provider class |
| `environments` | Named environment configs (backtesting, live-paper, live-interactive, etc.) |

### Brokerage credentials
All in `config.json` — API keys for:
- Interactive Brokers, Tradier, OANDA, FXCM, Coinbase, Binance, Bybit, Kraken, Alpaca, Charles Schwab, TradeStation, Tastytrade, and more.

### API credentials
- `job-user-id` and `api-access-token` — for QuantConnect cloud API access

### Data directory
- `Data/` contains sample data organized as: `Data/{securityType}/{market}/{resolution}/{ticker}/`
- Tick/Second/Minute: `date_tradeType.zip`
- Hour/Daily: `ticker.zip`

### External dependencies
- No database required — all data is flat-file based (CSV/ZIP)
- No message queue — in-process event handling
- Brokerage APIs for live trading (WebSocket + REST)
- Docker (`quantconnect/lean:foundation`) for CI and containerized development

### Python virtual environment
- Set `"python-venv"` in config.json to point to a venv
- `"python-additional-paths"` for import resolution

---

## 6. Build / Test / Release / Deploy

### CI Workflows (`.github/workflows/`)

| Workflow | File | Purpose |
|---|---|---|
| **Build & Test** | `gh-actions.yml` | Build + run all tests (excluding `TravisExclude` and `ResearchRegressionTests`) |
| **Regression Tests** | `regression-tests.yml` | Run only `RegressionTests` category |
| **Syntax Tests** | `syntax-tests.yml` | Python mypy type checking |
| **Benchmarks** | `benchmarks.yml` | Performance benchmarks vs master (self-hosted runner) |
| **Report Generator** | `report-generator.yml` | Report generation tests |
| **Research Regression** | `research-regression-tests.yml` | Research/QuantBook regression |
| **API Tests** | `api-tests.yml` | API integration tests |

All CI runs inside `quantconnect/lean:foundation` Docker container on ubuntu-24.04.

### Build command (CI):
```bash
dotnet build /p:Configuration=Release /v:quiet /p:WarningLevel=1 QuantConnect.Lean.sln
```

### Test command (CI):
```bash
dotnet test ./Tests/bin/Release/QuantConnect.Tests.dll \
  --blame-hang-timeout 300seconds --blame-crash \
  --filter "TestCategory!=TravisExclude&TestCategory!=ResearchRegressionTests" \
  -- TestRunParameters.Parameter\(name="log-handler", value="ConsoleErrorLogHandler"\)
```

### Docker images
- **Foundation image**: `quantconnect/lean:foundation` — base image (phusion/baseimage:jammy) with .NET, Python 3.11 (Miniconda), 100+ ML/data science packages (TensorFlow, Keras, scikit-learn, pandas, etc.), JDK 17. Built from `DockerfileLeanFoundation` (x86) / `DockerfileLeanFoundationARM` (ARM).
- **App image**: `Dockerfile` — copies built binaries into foundation image. Entry point: `dotnet QuantConnect.Lean.Launcher.dll`.
- **Jupyter image**: `DockerfileJupyter` — for research notebooks.

### Python stubs
On tagged releases matching master HEAD, `ci_build_stubs.sh` generates and publishes Python type stubs to PyPI.

### Versioning
- Version info in `Common/Properties/SharedAssemblyInfo.cs` (shared across all projects)
- NuGet packages published under `QuantConnect.*`
- Git tags trigger stub generation/publishing

### LEAN CLI (end-user tool)
```bash
pip install lean
lean backtest / lean live / lean optimize / lean research
```

---

## 7. Coding Conventions & Patterns

### Code style
- **C# coding guidelines**: Microsoft C# conventions
- **Indentation**: 4 spaces (soft tabs) — enforced via `.editorconfig`
- **Line length**: 150-character ruler (set in `.vscode/settings.json`)
- **JSON/YAML/csproj**: 2-space indent
- **Shell scripts**: LF line endings
- **Line endings**: `\n` (Unix) enforced in VS Code settings
- **Charset**: UTF-8 everywhere
- **Analysis**: `AnalysisMode=AllEnabledByDefault` in csproj files (with specific suppressions like `CA1062`)
- **ReSharper/DotSettings** (`QuantConnect.Lean.sln.DotSettings`): Braces required for all control structures; attributes never on same line as declarations; max 4 formal parameters per line; `CHOP_IF_LONG` for parameter lists

### Naming conventions
- C# classes: PascalCase
- C# private static fields: `aaBb` (camelCase) per DotSettings
- Interfaces: `I` prefix (`IAlgorithm`, `IBrokerage`, `IDataFeed`)
- Namespaces: `QuantConnect.*` (match directory structure)
- Algorithm files: Class name matches file name
- Regression algorithms: Suffix `RegressionAlgorithm`
- Python algorithms: snake_case method names (`initialize`, `on_data`, `set_holdings`) — mirrors C# API but in Pythonic style
- Python imports: `from AlgorithmImports import *` (unified import)

### Architecture patterns
- **Plugin architecture**: Engine components are pluggable via config.json class names, resolved at runtime via reflection/IoC
- **Interface-driven**: 46+ core interfaces in `Common/Interfaces/`. Engine programs against interfaces.
- **Event-driven**: Algorithm receives data through `OnData()`, `OnOrderEvent()`, etc.
- **Partial class pattern**: `QCAlgorithm` is split across 8 files (`QCAlgorithm.cs`, `QCAlgorithm.Trading.cs`, `QCAlgorithm.Indicators.cs`, `QCAlgorithm.History.cs`, `QCAlgorithm.Plotting.cs`, `QCAlgorithm.Universe.cs`, `QCAlgorithm.Framework.cs`, `QCAlgorithm.Python.cs`)
- **Handler pattern**: Setup handlers, result handlers, transaction handlers, data feed handlers — all swappable per environment
- **Factory pattern**: `BrokerageFactory`, data provider factories
- **Enumerator chain**: Composable data processing pipeline in Engine/DataFeeds (FillForwardEnumerator, FastForwardEnumerator, SynchronizingEnumerator)
- **Python wrapper pattern**: C# wrappers for Python implementations (`ExecutionModelPythonWrapper`, `PortfolioConstructionModelPythonWrapper`, etc.)
- **Algorithm Framework**: Modular alpha/execution/portfolio/risk/selection pipeline for structured strategy development
- **ProtoBuf serialization**: Data types use `[ProtoContract]` attributes for efficient serialization

### Testing conventions
- **NUnit 4.x** with `[TestFixture]`, `[Test]`, `[TestCase]`, `[TestCaseSource]`
- Test categories: `TravisExclude` (skipped in CI), `RegressionTests`, `ResearchRegressionTests`
- **Regression tests**: Full backtest runs that validate output statistics match expected values. Algorithm defines expected stats via `IRegressionAlgorithmDefinition`.
- All PRs **must** include unit tests
- Tests directory structure mirrors project structure

### Error handling / Logging
- Logging via `QuantConnect.Logging` (`Log.Trace()`, `Log.Error()`, `Log.Debug()`)
- **No logging inside Algorithm Framework modules** — production code should be silent
- No charting inside framework modules (consumes user resources)

### Algorithm Framework module guidelines
- Each module should do one focused role (separation of concerns)
- No notifications, logging, or charting inside modules
- Event handlers for extensibility

---

## 8. Important Files to Read First

1. **`readme.md`** — Project overview, installation instructions, CLI usage
2. **`CONTRIBUTING.md`** — Contribution workflow, code style requirements, PR process
3. **`Launcher/config.json`** — Central runtime configuration (understand all options)
4. **`Algorithm/QCAlgorithm.cs`** — Base algorithm class — the API users interact with
5. **`Common/Interfaces/IAlgorithm.cs`** — Core algorithm interface contract
6. **`Engine/Engine.cs`** — Main engine orchestration logic
7. **`Engine/LeanEngineAlgorithmHandlers.cs`** — Handler composition
8. **`Launcher/Program.cs`** — Application entry point
9. **`Tests/RegressionTests.cs`** — How regression tests work
10. **`.vscode/readme.md`** — Local development setup guide (VS Code)
11. **`.github/workflows/gh-actions.yml`** — Primary CI workflow
12. **`Data/readme.md`** — Data format documentation
13. **`Algorithm.Framework/QCAlgorithm.Framework.cs`** — Framework pipeline setup
14. **`Brokerages/Brokerage.cs`** — Brokerage base class
15. **`Common/Securities/`** — Security type definitions and models

---

## 9. Common Tasks Playbook

### Add a new C# algorithm
1. Create a new `.cs` file in `Algorithm.CSharp/`
2. Extend `QCAlgorithm` (or use Algorithm Framework)
3. Implement `Initialize()` and `OnData()` methods
4. Update `Launcher/config.json`: set `algorithm-type-name` to your class name
5. Build and run via `dotnet build && cd Launcher/bin/Debug && dotnet QuantConnect.Lean.Launcher.dll`

### Add a new Python algorithm
1. Create a new `.py` file in `Algorithm.Python/`
2. Extend `QCAlgorithm`
3. Update `Launcher/config.json`: set `algorithm-language` to `"Python"`, `algorithm-location` to the `.py` path
4. Build and run

### Add a new indicator
1. Create a new `.cs` file in `Indicators/`
2. Extend appropriate base class (e.g., `IndicatorBase<T>`, `WindowIndicator<T>`)
3. Add tests in `Tests/Indicators/`
4. Register in `Algorithm/QCAlgorithm.Indicators.cs` if adding a convenience method

### Add a new brokerage integration
1. Create brokerage implementation (typically in a separate repo/NuGet package)
2. Implement `IBrokerage` and `IBrokerageFactory` (base classes in `Brokerages/`)
3. Add environment configuration in `Launcher/config.json`
4. Add brokerage-specific config keys

### Add a regression test for an algorithm
1. Implement `IRegressionAlgorithmDefinition` on your algorithm class
2. Define expected statistics, language support, etc.
3. The regression test runner (`Tests/RegressionTests.cs`) will automatically pick it up
4. Run: `dotnet test --filter "TestCategory=RegressionTests"`

### Run a specific backtest locally
1. Edit `Launcher/config.json` — set algorithm name, language, location, and `"environment": "backtesting"`
2. `dotnet build QuantConnect.Lean.sln`
3. `cd Launcher/bin/Debug && dotnet QuantConnect.Lean.Launcher.dll`

### Debug a Python algorithm
1. Set `"debugging": true` and `"debugging-method": "DebugPy"` in `Launcher/config.json`
2. Launch LEAN (it will wait for debugger on port 5678)
3. In VS Code, use "Attach to Python" launch config

### Diagnose CI failure
1. Check which workflow failed in `.github/workflows/`
2. Most failures: build error or test failure
3. Reproduce locally: `dotnet build /p:Configuration=Release QuantConnect.Lean.sln`
4. For test failures: `dotnet test ./Tests/bin/Release/QuantConnect.Tests.dll --filter "TestCategory!=TravisExclude"`
5. For regression test failures: check that algorithm's expected statistics in its `IRegressionAlgorithmDefinition`
6. For syntax test failures: `pip install quantconnect-stubs mypy && python run_syntax_check.py`

### Use ToolBox for data conversion
1. See `ToolBox/README.md` for available converters
2. Tools include: `RandomDataGenerator`, `CoarseUniverseGenerator`, `AlgoSeekFuturesConverter`, `KaikoDataConverter`

---

## 10. Known Risks / Footguns / Gotchas

- **Config.json comments**: The file uses non-standard JSON comments (`//`). Some tools may reject it. VS Code may show warnings — can be ignored.
- **Data folder path**: `config.json` uses relative path `"../../../Data/"` from `Launcher/bin/Debug/`. If running from a different working directory, this will break. Use absolute path or ensure correct CWD.
- **CI runs in Docker**: All CI tests run inside `quantconnect/lean:foundation` Docker container, not on bare metal. Local test results may differ if Python or native dependencies differ.
- **Regression test statistics**: Regression tests compare exact output statistics. Any change to engine behavior (even rounding) can cause regression test failures across many algorithms. Verify carefully.
- **Algorithm.CSharp and Algorithm.Python contain regression algorithms**: Many files in these directories are regression test algorithms, not user examples. They implement `IRegressionAlgorithmDefinition`.
- **`TravisExclude` test category**: Historical name (from Travis CI era). Tests in this category are excluded from standard CI runs — they may require external services or long runtime.
- **Python support requires PythonNet**: The `QuantConnect.pythonnet` NuGet package bridges C# and Python. Python version must match what the foundation image expects (currently 3.11).
- **LocalPackages directory**: Used as a local NuGet source. The dev container setup adds it via `dotnet nuget add source`.
- **Large solution**: ~23 projects, 800+ C# algorithms, 430+ Python algorithms. Full build takes significant time. Use `--no-incremental` only when needed.
- **Massive core files**: Some key files are very large — `QCAlgorithm.Indicators.cs` (~283KB), `QCAlgorithm.cs` (~180KB), `QCAlgorithm.Python.cs` (~122KB), `Engine/TransactionHandlers/BrokerageTransactionHandler.cs` (~86KB), `Research/QuantBook.cs` (~62KB). Read specific sections rather than entire files.
- **Python syntax check threshold**: `run_syntax_check.py` requires >= 98.6% mypy success rate. New Python algorithms that fail type checking will cause CI failure.
- **TargetFramework changes**: Projects target `net10.0`. If you're on an older SDK, the build will fail. Check `dotnet --version`.
- **Foundation Docker image is large**: `DockerfileLeanFoundation` installs .NET, Python, R, and many libraries. Build times are long.
- **Branch naming convention**: Contributions should use `bug-<issue#>-<description>` or `feature-<issue#>-<description>`.

---

## 11. Open Questions / Unknowns

- **NuGet package publication process**: How/when NuGet packages are published is not fully documented in the repo. The `ci_build_stubs.sh` handles Python stubs, but the NuGet publish pipeline is unclear. Checked: `ci_build_stubs.sh`, `.github/workflows/`, no `nuget push` commands found in repo.
- **External brokerage repos**: Real brokerage implementations (Interactive Brokers, Alpaca, etc.) appear to live in separate repositories and are loaded as NuGet packages. The exact set of repos and their relationship to this repo is not documented here. Checked: `Brokerages/` only has base classes; `Launcher.csproj` doesn't reference brokerage NuGet packages directly.
- **Data acquisition**: How to obtain full market data for backtesting beyond the sample data in `Data/`. The readme mentions QuantConnect cloud and LEAN CLI, but the local data pipeline is not fully documented in-repo. Checked: `Data/readme.md`, `ToolBox/README.md`.
- **Release cadence**: No `CHANGELOG.md` or release notes found. Versioning appears tag-based but the cadence is unclear. Checked: root directory, `.github/`.
- **Python version compatibility**: The `.vscode/readme.md` mentions Python 3.11.14, but the `.travis.yml` (legacy) references 3.6. The current required Python version for local development is likely 3.11 but should be verified against the foundation Docker image. Checked: `.travis.yml`, `.vscode/readme.md`, `DockerfileLeanFoundation` (not fully read).

---

## 12. Evidence

Files referenced during analysis:

- `readme.md` — Project overview, installation, CLI usage
- `CONTRIBUTING.md` — Contribution guidelines, code style, PR workflow
- `Launcher/config.json` — Full runtime configuration (775 lines)
- `Launcher/QuantConnect.Lean.Launcher.csproj` — Launcher project and dependencies
- `QuantConnect.Lean.sln` — Solution file
- `.github/workflows/gh-actions.yml` — Primary CI (Build & Test)
- `.github/workflows/regression-tests.yml` — Regression test CI
- `.github/workflows/syntax-tests.yml` — Python syntax check CI
- `.github/workflows/benchmarks.yml` — Performance benchmark CI
- `.vscode/tasks.json` — VS Code build/test tasks
- `.vscode/launch.json` — VS Code launch/debug configurations
- `.vscode/readme.md` — Development setup guide
- `.devcontainer/devcontainer.json` — Dev container configuration
- `.editorconfig` — Code formatting rules
- `.travis.yml` — Legacy Travis CI config
- `Dockerfile` — App Docker image
- `DockerfileJupyter` — Jupyter Docker image
- `Data/readme.md` — Data format documentation
- `Tests/readme.md` — Testing guide
- `Tests/QuantConnect.Tests.csproj` — Test project config (NUnit 4.x)
- `Tests/RegressionTests.cs` — Regression test runner
- `Common/QuantConnect.csproj` — Common library project
- `mypy.ini` — Python type checking config
- `Algorithm/` directory listing — QCAlgorithm source files
- `Engine/` directory listing — Engine subsystem structure
- `Brokerages/` directory listing — Brokerage infrastructure
- `Indicators/` directory listing — Technical indicators
- `ToolBox/` directory listing — Data tools
- `Research/` directory listing — Jupyter/QuantBook support
- `Optimizer/` directory listing — Optimization framework
- `Report/` directory listing — Report generation
