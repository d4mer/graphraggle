"""Guard test for compose.yml (packet-26: repo must match production).

Production was fixed on 2026-10-11 so Office/PDF files ingest on LightRAG
v1.5.7. Root cause: LightRAG's upload endpoint writes to the ``--input-dir`` CLI
argument while its parser looks the file up via the ``INPUT_DIR`` ENV var (image
default ``/app/data/inputs``). They differed, and the input dir also overlapped
the folder the ingest worker scans, so uploads either 409'd ("Input directory
already contains a file with the same canonical basename") or failed parsing
("Parse worker failed (native): legacy source file not found"). The fix is that
LightRAG gets its OWN input dir with ``--input-dir`` and ``INPUT_DIR`` equal.

These tests fail if that reconciliation drifts back. There is no YAML library in
the venv and adding a dependency for one test is not worth it, so this file
carries a small parser for the YAML subset compose.yml actually uses
(nested mappings, block sequences, flow sequences, quoted scalars, comments).

No network, no docker, no database.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

COMPOSE_PATH = Path(__file__).resolve().parents[1] / "compose.yml"
GITIGNORE_PATH = Path(__file__).resolve().parents[1] / ".gitignore"
COMPOSE_BUILD_PATH = COMPOSE_PATH.parent / "compose.build.yml"
INSTALLER_PATH = COMPOSE_PATH.parent / "scripts" / "install_rag_stack.sh"
DOCS_DIR = COMPOSE_PATH.parent / "docs"
# Archived evidence and past briefs quote whatever was true then; a documentation guard must
# be satisfied by the docs an operator actually reads.
DOCUMENTATION_ARCHIVE_PARTS = {"runs", "briefs"}

# The container path the ingest worker's SOURCE_DOCS_DIR points at
# (./source_docs is mounted into gateway-api and ingest-worker).
WORKER_SCANNED_LIGHTRAG_PATH = "/data/source_docs"
SECRETISH_KEY = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS)", re.IGNORECASE)
LITERAL_SECRET = re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b")


# ── Minimal YAML-subset parser ──────────────────────────────────────────────

def _strip_comment(line: str) -> str:
    out: list[str] = []
    quote: str | None = None
    for index, char in enumerate(line):
        if quote:
            out.append(char)
            if char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
            out.append(char)
            continue
        if char == "#" and (index == 0 or line[index - 1] in " \t"):
            break
        out.append(char)
    return "".join(out).rstrip()


def _split_flow(inner: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    for char in inner:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
            current.append(char)
            continue
        if char == ",":
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _scalar(token: str):
    token = token.strip()
    if token.startswith("[") and token.endswith("]"):
        inner = token[1:-1].strip()
        return [] if not inner else [_scalar(part) for part in _split_flow(inner)]
    if token.startswith("{") and token.endswith("}"):
        inner = token[1:-1].strip()
        if not inner:
            return {}
        return {pair.split(":", 1)[0].strip(): _scalar(pair.split(":", 1)[1]) for pair in _split_flow(inner)}
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    if token in ("true", "True"):
        return True
    if token in ("false", "False"):
        return False
    return token


def _parse_lines(lines: list[tuple[int, str]], index: int, parent_indent: int):
    if index >= len(lines):
        return None, index
    indent, content = lines[index]
    if content.startswith("- "):
        sequence: list = []
        while index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
            item = lines[index][1][2:].strip()
            index += 1
            if item:
                sequence.append(_scalar(item))
            else:
                child, index = _parse_lines(lines, index, indent)
                sequence.append(child)
        return sequence, index
    mapping: dict = {}
    while index < len(lines) and lines[index][0] == indent:
        key, _, value = lines[index][1].partition(":")
        key = key.strip().strip("\"'")
        value = value.strip()
        index += 1
        if value:
            mapping[key] = _scalar(value)
        elif index < len(lines) and lines[index][0] > indent:
            child, index = _parse_lines(lines, index, indent)
            mapping[key] = child
        else:
            mapping[key] = None
    return mapping, index


def load_compose(path: Path = COMPOSE_PATH) -> dict:
    lines: list[tuple[int, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        cleaned = _strip_comment(raw)
        if not cleaned.strip():
            continue
        lines.append((len(cleaned) - len(cleaned.lstrip(" ")), cleaned.strip()))
    document, consumed = _parse_lines(lines, 0, -1)
    assert consumed == len(lines), "compose.yml parser stopped early; it hit unsupported YAML"
    return document


# ── Guard assertions ────────────────────────────────────────────────────────

class TestComposeConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compose = load_compose()
        cls.services = cls.compose["services"]
        cls.lightrag = cls.services["lightrag-server"]

    def _command_args(self) -> list[str]:
        command = self.lightrag.get("command")
        self.assertIsInstance(command, list, "lightrag-server command must be a list")
        return [str(item) for item in command]

    def _volumes(self) -> list[str]:
        volumes = self.lightrag.get("volumes") or []
        return [str(item) for item in volumes]

    def test_compose_parses_and_has_the_expected_services(self):
        for name in ("lightrag-server", "gateway-api", "ingest-worker", "open-webui"):
            self.assertIn(name, self.services)

    def test_input_dir_argument_equals_input_dir_environment(self):
        """(a) --input-dir and INPUT_DIR must name the same directory."""
        args = self._command_args()
        self.assertIn("--input-dir", args)
        arg_value = args[args.index("--input-dir") + 1]
        environment = self.lightrag.get("environment") or {}
        self.assertIn("INPUT_DIR", environment, "INPUT_DIR env var is required")
        self.assertEqual(str(environment["INPUT_DIR"]), arg_value)

    def test_lightrag_input_dir_is_not_the_worker_scanned_directory(self):
        """(b) LightRAG needs an input dir of its own."""
        args = self._command_args()
        input_dir = args[args.index("--input-dir") + 1]
        self.assertNotEqual(input_dir, WORKER_SCANNED_LIGHTRAG_PATH)
        self.assertNotEqual(input_dir, "/app/source_docs")

    def test_lightrag_input_dir_is_mounted_and_source_docs_mount_kept(self):
        args = self._command_args()
        input_dir = args[args.index("--input-dir") + 1]
        mounts = {item.rsplit(":", 1)[0]: item.rsplit(":", 1)[1] for item in self._volumes()}
        self.assertIn(
            input_dir,
            mounts.values(),
            f"nothing mounts LightRAG's input dir {input_dir} into the container",
        )
        host_dir = next(host for host, target in mounts.items() if target == input_dir)
        self.assertNotEqual(host_dir, "./source_docs")
        self.assertEqual(host_dir, "./lightrag_inputs")
        self.assertIn("./source_docs", mounts, "./source_docs must stay mounted")

    def test_lightrag_image_tag_is_pinned(self):
        """(c) no :latest / :main on the LightRAG image."""
        image = str(self.lightrag.get("image") or "")
        self.assertTrue(image.startswith("ghcr.io/hkuds/lightrag:"))
        tag = image.rsplit(":", 1)[1]
        self.assertNotIn(tag.lower(), {"latest", "main", "stable"})
        self.assertRegex(tag, r"^v?\d+(\.\d+)+$")

    def test_open_webui_image_tag_is_pinned(self):
        image = str(self.services["open-webui"].get("image") or "")
        tag = image.rsplit(":", 1)[1]
        self.assertNotIn(tag.lower(), {"latest", "main", "stable"})

    def test_no_literal_secret_values_in_environment(self):
        """(d) every secret-ish env value is a ${...} reference or empty."""
        offenders: list[str] = []
        for service_name, service in self.services.items():
            environment = service.get("environment") or {}
            if not isinstance(environment, dict):
                continue
            for key, value in environment.items():
                if not SECRETISH_KEY.search(str(key)):
                    continue
                text = "" if value is None else str(value)
                if text == "" or text.startswith("${"):
                    continue
                offenders.append(f"{service_name}.environment.{key}")
        self.assertEqual(offenders, [], f"literal secret values in compose.yml: {offenders}")

    def test_openai_api_keys_is_parameterised(self):
        environment = self.services["open-webui"].get("environment") or {}
        self.assertIn("OPENAI_API_KEYS", environment)
        self.assertEqual(environment["OPENAI_API_KEYS"], "${OPENWEBUI_OPENAI_API_KEYS:-}")

    def test_compose_text_contains_no_token_shaped_strings(self):
        text = COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertIsNone(LITERAL_SECRET.search(text))

    def test_ports_match_production(self):
        def host_ports(service: str) -> list[str]:
            return [str(item).split(":")[0] for item in (self.services[service].get("ports") or [])]

        self.assertEqual(host_ports("lightrag-server"), ["9621"])
        self.assertEqual(host_ports("gateway-api"), ["8020"])
        self.assertEqual(host_ports("open-webui"), ["3010"])

    def test_open_webui_hyperqwen_connection_is_present(self):
        environment = self.services["open-webui"].get("environment") or {}
        self.assertEqual(
            environment.get("OPENAI_API_BASE_URLS"),
            "http://192.168.1.195:1234/v1;http://192.168.1.195:18020/v1",
        )
        self.assertEqual(environment.get("OPENCLAW_BRIDGE_STATE_DIR"), "/app/backend/data/openclaw-bridge")
        self.assertIn("host.docker.internal:host-gateway", [str(h) for h in (self.services["open-webui"].get("extra_hosts") or [])])

    def test_gitignore_covers_the_lightrag_input_dir(self):
        lines = [line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()]
        self.assertIn("lightrag_inputs/", lines)


class TestLlmProfileOverlay(unittest.TestCase):
    """The one-step LLM switch (docs/ops/llm-profiles-runbook.md).

    Since 2026-12-04 the primary answer model is qwen4-35b on macbookm1's oMLX and the
    fallback is sigma qwen3.8-flash. The switch is two env files plus one variable, so
    these tests pin the four things that make it safe:

    1. every LLM-consuming service loads `.env` FIRST and the profile second, because in
       Compose the last env file wins for a repeated key;
    2. the default profile is `qwen4`, so a plain `docker compose up -d` - by whoever,
       days after an incident switch - lands on the primary rather than on whatever the
       host's untracked `.env` happens to name. The old shape (default profile set
       nothing) made the primary a fact about one untracked file;
    3. the committed profile carries model IDENTITY only - never a credential; its values
       are the operator's decision, written down so a change to them is a reviewable diff;
    4. every other profile is gitignored, because it carries that host's key.
    """

    PROFILE_LINE = ".env.llm.${LLM_PROFILE:-qwen4}"
    SERVICES = ("lightrag-server", "gateway-api", "ingest-worker")
    PRIMARY = {"LLM_MODEL": "qwen4-35b",
               "LLM_BINDING_HOST": "http://192.168.1.190:1234/v1"}

    @classmethod
    def setUpClass(cls):
        cls.compose = load_compose()
        cls.services = cls.compose["services"]

    def test_every_llm_service_loads_env_then_the_profile(self):
        for name in self.SERVICES:
            env_file = self.services[name].get("env_file")
            self.assertEqual([str(item) for item in env_file], [".env", self.PROFILE_LINE],
                             f"{name}: the profile must overlay .env, never be overridden by it")

    def test_the_default_profile_names_the_primary_model(self):
        path = COMPOSE_PATH.parent / ".env.llm.qwen4"
        self.assertTrue(path.is_file(),
                        "a missing default profile file makes every `compose up` fail")
        settings = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                settings[key.strip()] = value.strip()
        self.assertEqual(settings, self.PRIMARY,
                         "the committed default profile IS production's primary LLM; "
                         "changing it is an operator decision, not a drive-by edit")

    def test_the_committed_profile_holds_no_credential(self):
        path = COMPOSE_PATH.parent / ".env.llm.qwen4"
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key = line.partition("=")[0]
                self.assertNotRegex(key, SECRETISH_KEY,
                                    f"{key}: credentials stay in the host's .env, and "
                                    "a committed profile must never grow one")
        self.assertIsNone(LITERAL_SECRET.search(text))

    def test_gitignore_keeps_every_other_profile_out_of_the_repo(self):
        lines = [line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()]
        self.assertIn(".env.llm.*", lines, "a fallback profile carries that host's key")
        self.assertIn("!.env.llm.qwen4", lines, "the committed default must survive the ignore")
        self.assertNotIn("!.env.llm.sigma", lines,
                         "the fallback profile is host-local: it holds the sigma key")


class TestGatewayImageIsPinnedNotBuilt(unittest.TestCase):
    """compose.yml must not be able to build the gateway from the host's working tree.

    Found during the 2026-12-14 `rerank-gpu-1` deploy (ops report
    `~/rag-project/scratch/rerank-gpu/REPORT.md`, deviation 4): `~/rag-project` on the Thinkpad
    is a working directory, not a checkout of the tag the stack runs — its `app/` had no
    `rerank_gate.py`. Both gateway services carried `build: {context: .,
    dockerfile: Containerfile}`, so an ordinary `docker compose build` / `up --build` there
    builds and starts a gateway WITHOUT the feature production is running, successfully. The
    command was not wrong; the tree was.

    Four properties keep that shut:

    1. `compose.yml` names the image through `GATEWAY_IMAGE_TAG` (the pin) and defines **no**
       build, so there is nothing for `--build` to act on;
    2. `pull_policy: never` stays, so a tag that is not on the host is a refused start rather
       than a registry pull — loud failure over silent downgrade;
    3. the build definition exists only in `compose.build.yml`, which carries no `image:` and no
       `pull_policy:`, so naming it cannot retag a running service either;
    4. the installer's first-install build path stays exactly as it was: for a first install the
       tree on disk *is* what you mean to run, and the generated file is byte-identical.
    """

    GATEWAY_SERVICES = ("gateway-api", "ingest-worker")
    PINNED_IMAGE = "local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}"

    @classmethod
    def setUpClass(cls):
        cls.compose = load_compose()
        cls.services = cls.compose["services"]
        cls.compose_text = COMPOSE_PATH.read_text(encoding="utf-8")
        cls.overlay = load_compose(COMPOSE_BUILD_PATH)

    def test_no_gateway_service_can_be_built_from_compose_yml(self):
        for name in self.GATEWAY_SERVICES:
            self.assertNotIn("build", self.services[name],
                             f"{name} has a build block again: on a host whose tree is not the "
                             "running tag, `up --build` there rebuilds production from stale code")

    def test_both_gateway_images_are_the_pinned_variable_not_a_literal_tag(self):
        for name in self.GATEWAY_SERVICES:
            image = str(self.services[name].get("image") or "")
            self.assertEqual(image, self.PINNED_IMAGE,
                             f"{name}: the tag must come from GATEWAY_IMAGE_TAG so the host can "
                             "pin it in .env and read it back; a literal tag here is a second, "
                             "hidden place to decide what runs")
        self.assertNotIn("image: local/rag-gateway:latest", self.compose_text,
                         "compose.yml must not still name :latest literally")

    def test_pull_policy_never_stays_on_the_local_images(self):
        # Without this, a missing pinned tag would reach for a registry (and fail confusingly);
        # with it, compose refuses to start the service, which is the loud half of the design.
        for name in self.GATEWAY_SERVICES:
            self.assertEqual(str(self.services[name].get("pull_policy")), "never",
                             f"{name}: local-only images must never be pulled")

    def test_the_build_overlay_builds_both_services_and_retags_nothing(self):
        overlay_services = self.overlay["services"]
        self.assertEqual(set(overlay_services), set(self.GATEWAY_SERVICES),
                         "the override should cover exactly the locally-built services")
        for name in self.GATEWAY_SERVICES:
            entry = overlay_services[name]
            self.assertEqual(entry.get("build"), {"context": ".", "dockerfile": "Containerfile"},
                             f"{name}: compose.yml has no build, so this file is the only place "
                                 "the image definition lives")
            for forbidden in ("image", "pull_policy", "container_name"):
                self.assertNotIn(forbidden, entry,
                                 f"{name}: an override that can set {forbidden} can retag or "
                                 "re-point a running service while you are only trying to build")

    def test_every_variable_compose_interpolates_is_written_down_in_the_docs(self):
        """A `${VAR:-default}` nobody documented is a hidden switch on production.

        The `:-latest` default is exactly such a switch, so it must be named in the docs an
        operator reads; the guard is general, so the next interpolated variable cannot arrive
        undocumented either.
        """
        names = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)(?::-[0-9A-Za-z._/:;-]*)?\}",
                               self.compose_text))
        self.assertIn("GATEWAY_IMAGE_TAG", names,
                      "the pin must stay a variable in compose.yml, not a hardcoded tag")
        documented: set[str] = set()
        for path in DOCS_DIR.rglob("*.md"):
            if DOCUMENTATION_ARCHIVE_PARTS.intersection(path.parts):
                continue
            documented.update(re.findall(r"\b([A-Z][A-Z0-9_]{3,})\b", path.read_text(encoding="utf-8")))
        self.assertEqual(sorted(names - documented), [],
                         "compose interpolates these and no live doc mentions them: "
                         + ", ".join(sorted(names - documented)))

    def test_the_installer_still_builds_on_first_install(self):
        """The installer is the opposite case, pinned so nobody 'fixes' it into the prod shape.

        A first install has no image to name: it must build, from the tree the script just
        wrote. Changing this changes what every new install gets.
        """
        script = INSTALLER_PATH.read_text(encoding="utf-8")
        self.assertIn('podman compose -f "$PROJECT_DIR/compose.yml" -p ragproj up -d --build',
                      script, "the installer no longer builds the image it just scaffolded")
        self.assertEqual(script.count("dockerfile: Containerfile"), 2,
                         "the generated compose must keep a build block for both gateway "
                         "services (repo compose.yml has none by design, the generated one needs both)")
        self.assertIn("image: local/rag-gateway:latest", script,
                      "a fresh install has nothing to pin yet; it gets :latest until an operator "
                      "sets GATEWAY_IMAGE_TAG")


if __name__ == "__main__":
    unittest.main()
