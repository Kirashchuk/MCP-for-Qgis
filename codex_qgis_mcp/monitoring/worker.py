import argparse
import json
import time

from .service import MonitoringService


def main():
    parser = argparse.ArgumentParser(description="Run one idempotent field-monitoring worker job and exit.")
    parser.add_argument("--provider", choices=["mock", "cdse", "cdse_cog"], default=None)
    parser.add_argument("--start-date", default=None)
    parser.add_argument("--end-date", default=None)
    parser.add_argument("--max-cloud-cover", type=float, default=80.0)
    parser.add_argument("--loop", action="store_true", help="Run continuously as a scheduler worker.")
    parser.add_argument("--interval-seconds", type=int, default=21600)
    args = parser.parse_args()
    if args.interval_seconds < 60:
        parser.error("--interval-seconds must be at least 60")
    service = MonitoringService()
    while True:
        try:
            result = service.run_job(
                provider=args.provider,
                start_date=args.start_date,
                end_date=args.end_date,
                max_cloud_cover=args.max_cloud_cover,
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:
            print(json.dumps({"state": "failed", "error": str(exc)}, ensure_ascii=False), flush=True)
            if not args.loop:
                raise
        if not args.loop:
            break
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
