import argparse
import os
from datetime import date, timedelta

import uvicorn
from dotenv import load_dotenv

from .business_plan import BusinessPlanService
from .preview_app import create_app


def build_parser():
    parser = argparse.ArgumentParser(description="Run the local QGIS web preview server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--business-plan-file", default=None)
    parser.add_argument("--business-plan-sheet", default=None)
    parser.add_argument("--with-scheduler", action="store_true")
    parser.add_argument("--scheduler-interval-seconds", type=int, default=None)
    return parser


def main():
    load_dotenv()
    args = build_parser().parse_args()
    business_plan_service = BusinessPlanService(
        file_path=args.business_plan_file,
        sheet_name=args.business_plan_sheet,
    )
    monitoring_service = None
    scheduler = None
    if args.with_scheduler:
        # Keep the lightweight preview/QGIS host usable without importing the
        # raster stack unless scheduled monitoring is explicitly enabled.
        from .monitoring import MonitoringService
        from .monitoring.scheduler import MonitoringScheduler

        monitoring_service = MonitoringService()
        interval = args.scheduler_interval_seconds or int(os.environ.get("QGIS_MONITOR_SCHEDULER_INTERVAL", "21600"))
        lookback_days = max(1, int(os.environ.get("QGIS_MONITOR_SCHEDULER_LOOKBACK_DAYS", "7")))
        max_cloud_cover = float(os.environ.get("QGIS_MONITOR_SCHEDULER_MAX_CLOUD", "70"))
        end_date = date.today()
        scheduler = MonitoringScheduler(
            monitoring_service,
            interval_seconds=interval,
            job_kwargs={
                "provider": monitoring_service.settings.provider,
                "start_date": (end_date - timedelta(days=lookback_days)).isoformat(),
                "end_date": end_date.isoformat(),
                "max_cloud_cover": max_cloud_cover,
            },
        )
        scheduler.start()
    try:
        uvicorn.run(
            create_app(
                host=args.host,
                port=args.port,
                business_plan_service=business_plan_service,
                monitoring_service=monitoring_service,
                monitoring_scheduler=scheduler,
            ),
            host=args.host,
            port=args.port,
            log_level="info",
        )
    finally:
        if scheduler:
            scheduler.stop()


if __name__ == "__main__":
    main()
