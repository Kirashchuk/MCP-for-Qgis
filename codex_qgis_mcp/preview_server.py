import argparse

import uvicorn

from .business_plan import BusinessPlanService
from .preview_app import create_app


def build_parser():
    parser = argparse.ArgumentParser(description="Run the local QGIS web preview server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--business-plan-file", default=None)
    parser.add_argument("--business-plan-sheet", default=None)
    return parser


def main():
    args = build_parser().parse_args()
    business_plan_service = BusinessPlanService(
        file_path=args.business_plan_file,
        sheet_name=args.business_plan_sheet,
    )
    uvicorn.run(
        create_app(host=args.host, port=args.port, business_plan_service=business_plan_service),
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
