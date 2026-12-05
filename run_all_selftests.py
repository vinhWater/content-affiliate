# -*- coding: utf-8 -*-
"""
Chay toan bo cac bo tu kiem tra cua Module 1 bang mot lenh.

    python run_all_selftests.py            # che do mock, khong ton tien, khong can mang
    python run_all_selftests.py -v         # in ca output cua bo bi loi

Moi module duoi day co mot ham _self_test() chay duoc doc lap. Script nay goi
tung module nhu mot tien trinh rieng de mot bo loi khong anh huong bo khac.
"""
import os
import subprocess
import sys
import time

MODULES = [
    ("B0.1  Tang LLM", "module_1.llm"),
    ("B0.2  BaseSubAgent + state", "module_1.agents.base"),
    ("B2.2  EvidenceValidator", "module_1.core.validator"),
    ("B1.1  OpenClaw client", "module_1.services.openclaw_client"),
    ("B1.3  Search client", "module_1.services.search_client"),
    ("B3.3  Webhook (HMAC + retry)", "module_1.services.webhook"),
    ("--    Fetch policy (robots.txt)", "module_1.services.fetch_policy"),
    ("B1.1  Product Fact Collector", "module_1.agents.fact_collector_agent"),
    ("B1.2  Pain-point Analyst", "module_1.agents.pain_point_agent"),
    ("B1.3  SERP Analyst", "module_1.agents.serp_agent"),
    ("B1.4  Gap-filling Researcher", "module_1.agents.gap_filling_agent"),
    ("B1.5  Insight Synthesizer", "module_1.agents.synthesizer"),
    ("B3.1  Database (SQLite)", "module_1.storage.db"),
    ("B3.1  Repository", "module_1.storage.repository"),
    ("B2.3  FileParser (CSV/JSON)", "module_1.services.file_parser"),
    ("B2.3  InputNormalizer 5 che do", "module_1.services.normalizer"),
    ("B2.1  ResearchGraph (LangGraph)", "module_1.graph.research_graph"),
    ("B1.5  Orchestrator (dieu phoi)", "module_1.agents.research_agent"),
    ("--    API (FastAPI)", "module_1.main"),
    ("B4.1  Sinh brief mau", "module_1.scripts.generate_sample_briefs"),
    ("B3.3  Export OpenAPI", "module_1.scripts.export_openapi"),
    ("B3.4  Dashboard (HTML + JS)", "module_1.scripts.check_dashboard"),
    # Chỉ kiểm cấu trúc, không cần cài n8n. Chạy thật: module_1\n8n\check_flow_e2e.py
    ("B4.3  Flow n8n (cau truc + JS)", "module_1.n8n.build_flow"),
    ("B4.2  Bo danh gia", "module_1.eval.run_eval"),
    ("B4.2  Tap nhan UIT-ViSFD", "module_1.eval.build_visfd_sets"),
]

# Mot so module can co dang `--self-test` thay vi chay thang
SELF_TEST_FLAG = {
    "module_1.scripts.generate_sample_briefs",
    "module_1.scripts.export_openapi",
    "module_1.scripts.check_dashboard",
    "module_1.n8n.build_flow",
    "module_1.eval.run_eval",
    "module_1.eval.build_visfd_sets",
}

# Che do khong ton tien, khong goi mang. Dat trong env de ghi de .env.
MOCK_ENV = {
    "LLM_MODE": "mock",
    "SEARCH_PROVIDER": "mock",
    "OPENCLAW_MODE": "mock",
    "RESPECT_ROBOTS": "false",
    "FETCH_DELAY_S": "0",
    # Cache trang trong RAM: phep thu khong duoc tao file co so du lieu that
    "URL_CACHE": "memory",
    "PYTHONIOENCODING": "utf-8",
}


def main() -> int:
    verbose = "-v" in sys.argv or "--verbose" in sys.argv
    env = {**os.environ, **MOCK_ENV}
    root = os.path.dirname(os.path.abspath(__file__))

    print("=" * 72)
    print("Module 1 - chay toan bo bo tu kiem tra (che do mock)")
    print("=" * 72)

    failed = []
    started = time.perf_counter()

    for label, module in MODULES:
        t0 = time.perf_counter()
        command = [sys.executable, "-m", module]
        if module in SELF_TEST_FLAG:
            command.append("--self-test")
        proc = subprocess.run(
            command,
            cwd=root, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        took = time.perf_counter() - t0
        status = "DAT " if proc.returncode == 0 else "LOI "
        print(f"  {status} {label:<34} {took:5.2f}s  {module}")

        if proc.returncode != 0:
            failed.append((label, module, proc))

    print("-" * 72)
    total = len(MODULES)
    print(f"  {total - len(failed)}/{total} bo dat trong {time.perf_counter() - started:.1f}s")

    for label, module, proc in failed:
        print("\n" + "=" * 72)
        print(f"LOI: {label}  ({module})")
        print("=" * 72)
        tail = (proc.stdout or "") + (proc.stderr or "")
        print("\n".join(tail.splitlines()[-40:]) if not verbose else tail)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
