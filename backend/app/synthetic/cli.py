import argparse
import json

from backend.app.database import Base, SessionLocal, engine
from backend.app.synthetic.generator import SyntheticDataEngine, reset_synthetic_database


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RECON Indian E-Commerce Synthetic Data Engine CLI"
    )
    parser.add_argument(
        "command",
        choices=["generate", "reset"],
        help="Action to perform",
    )
    parser.add_argument(
        "--profile",
        choices=["DEVELOPMENT", "DEMONSTRATION", "STRESS"],
        default="DEVELOPMENT",
        help="Dataset scale profile (10k / 100k / 1M)",
    )
    parser.add_argument("--seed", type=int, default=20261218, help="Deterministic RNG seed")
    parser.add_argument("--count", type=int, default=None, help="Override transaction count")
    parser.add_argument("--scenarios", type=int, default=None, help="Override scenario count")
    args = parser.parse_args()

    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        if args.command == "reset":
            reset_synthetic_database(db)
            print(json.dumps({"status": "reset"}))
            return

        result = SyntheticDataEngine(db, seed=args.seed).generate(
            profile=args.profile,
            total_transactions=args.count,
            scenario_count=args.scenarios,
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
