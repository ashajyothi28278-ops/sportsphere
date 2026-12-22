"""SportSphere: Cloud-Based Sports Event Management and Ticketing Platform.

Single-file Flask backend supporting:
- AWS Mode: Amazon DynamoDB + Amazon SNS authenticated via Boto3 default
  credential provider chain (IAM Role / EC2 Instance Profile). No hardcoded
  AWS credentials anywhere.
- Local Demo Mode: Persistent thread-safe JSON storage in instance/demo_data.json
  with simulated Amazon SNS notification logging.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# ---------------------------------------------------------------------------
# Configuration (non-secret environment variables only)
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DB_PATH = INSTANCE_DIR / "demo_data.json"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("sportsphere")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

APP_MODE_CONFIG = os.environ.get("APP_MODE", "auto").strip().lower()
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1").strip()
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

TABLE_NAMES = {
    "events": os.environ.get("SPORTSPHERE_EVENTS_TABLE", "SportSphere_Events"),
    "bookings": os.environ.get("SPORTSPHERE_BOOKINGS_TABLE", "SportSphere_Bookings"),
    "registrations": os.environ.get(
        "SPORTSPHERE_REGISTRATIONS_TABLE", "SportSphere_Registrations"
    ),
    "users": os.environ.get("SPORTSPHERE_USERS_TABLE", "SportSphere_Users"),
    "notifications": os.environ.get(
        "SPORTSPHERE_NOTIFICATIONS_TABLE", "SportSphere_Notifications"
    ),
}

ALLOWED_SPORTS = [
    "Football",
    "Cricket",
    "Basketball",
    "Tennis",
    "Motorsport",
    "Athletics",
]
ALLOWED_EVENT_STATUSES = ["ON_SALE", "LIVE", "SOLD_OUT", "COMPLETED", "CANCELLED"]
SERVICE_FEE_RATE = 0.05

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def make_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def make_ticket_code() -> str:
    chunk_a = secrets.token_hex(2).upper()
    chunk_b = secrets.token_hex(2).upper()
    return f"SSP-{chunk_a}-{chunk_b}"


def is_valid_email(value: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value or ""))


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return default


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def to_dynamodb(obj: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(round(obj, 4)))
    if isinstance(obj, int):
        return obj
    if isinstance(obj, list):
        return [to_dynamodb(v) for v in obj]
    if isinstance(obj, dict):
        return {k: to_dynamodb(v) for k, v in obj.items() if v is not None}
    return obj


def from_dynamodb(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to int/float."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, list):
        return [from_dynamodb(v) for v in obj]
    if isinstance(obj, dict):
        return {k: from_dynamodb(v) for k, v in obj.items()}
    return obj


def public_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "user_id": user.get("user_id"),
        "name": user.get("name"),
        "email": user.get("email"),
        "role": user.get("role", "fan"),
        "phone": user.get("phone", ""),
        "favorite_sport": user.get("favorite_sport", "Football"),
        "created_at": user.get("created_at", ""),
    }


def compute_event_metrics(event: dict[str, Any]) -> dict[str, Any]:
    """Attach computed capacity, availability, and min price fields."""
    item = copy.deepcopy(event)
    tiers = item.get("ticket_tiers") or []
    total_cap = sum(safe_int(t.get("capacity")) for t in tiers)
    total_rem = sum(safe_int(t.get("remaining")) for t in tiers)
    prices = [safe_float(t.get("price")) for t in tiers if safe_float(t.get("price")) >= 0]
    item["total_capacity"] = total_cap
    item["total_remaining"] = total_rem
    item["tickets_sold"] = max(0, total_cap - total_rem)
    item["min_price"] = min(prices) if prices else 0.0
    item["max_price"] = max(prices) if prices else 0.0
    item["occupancy_pct"] = (
        round((item["tickets_sold"] / total_cap) * 100, 1) if total_cap > 0 else 0.0
    )
    return item


def assign_seat_labels(zone: str, start_idx: int, qty: int) -> list[str]:
    prefix = re.sub(r"[^A-Z0-9]", "", (zone or "GA").upper())[:3] or "GA"
    labels = []
    rows = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    for offset in range(qty):
        n = start_idx + offset
        row_letter = rows[(n // 20) % len(rows)]
        seat_num = (n % 20) + 1
        labels.append(f"{prefix}-{row_letter}{seat_num:02d}")
    return labels


# ---------------------------------------------------------------------------
# Default Realistic SportSphere Seed Data
# ---------------------------------------------------------------------------


def build_seed_data() -> dict[str, Any]:
    now = utc_now_iso()
    today = dt.date.today()

    def future_date(days: int) -> str:
        return (today + dt.timedelta(days=days)).isoformat()

    events = [
        {
            "event_id": "EVT-FB-2026-01",
            "title": "Continental Champions Cup Final",
            "sport": "Football",
            "league": "Continental Pro League",
            "venue": "Apex National Stadium",
            "city": "London",
            "country": "UK",
            "event_date": future_date(12),
            "event_time": "19:45",
            "status": "ON_SALE",
            "featured": True,
            "registration_open": False,
            "teams": ["Northbridge United", "Metro Athletic FC"],
            "banner_image": "/static/images/event-football.jpg",
            "description": (
                "The season's flagship knockout final under the floodlights at Apex National Stadium. "
                "Experience elite European club football, pre-match fan zone entertainment, "
                "and instant mobile gate entry."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-vip",
                    "name": "VIP Hospitality Suite",
                    "zone": "VIP",
                    "price": 320.0,
                    "capacity": 40,
                    "remaining": 14,
                    "perks": "Private lounge, gourmet dining, pitch-side view, priority gate",
                },
                {
                    "tier_id": "tier-lower",
                    "name": "Lower Bowl Sideline",
                    "zone": "LB",
                    "price": 145.0,
                    "capacity": 200,
                    "remaining": 62,
                    "perks": "Center-line sightlines, close to pitch action",
                },
                {
                    "tier_id": "tier-club",
                    "name": "Club Terrace",
                    "zone": "CT",
                    "price": 95.0,
                    "capacity": 180,
                    "remaining": 88,
                    "perks": "Elevated panoramic view with concourse bar access",
                },
                {
                    "tier_id": "tier-upper",
                    "name": "Upper Stand North",
                    "zone": "UN",
                    "price": 55.0,
                    "capacity": 300,
                    "remaining": 175,
                    "perks": "Supporters atmosphere section, covered seating",
                },
            ],
            "updates": [
                {
                    "update_id": "UPD-01",
                    "title": "Gates Open Early at 17:30",
                    "message": "Supporters fan zone and live DJ sets begin 2 hours before kickoff. Scan your SportSphere e-ticket at Gates A–D.",
                    "created_at": now,
                }
            ],
            "created_at": now,
            "updated_at": now,
        },
        {
            "event_id": "EVT-CR-2026-02",
            "title": "Global T20 Twilight Showdown",
            "sport": "Cricket",
            "league": "Premier T20 Series",
            "venue": "Emerald Bay Oval",
            "city": "Mumbai",
            "country": "India",
            "event_date": future_date(5),
            "event_time": "18:30",
            "status": "LIVE",
            "featured": True,
            "registration_open": False,
            "teams": ["Bay Strikers XI", "Royal Chargers"],
            "banner_image": "/static/images/event-cricket.jpg",
            "description": (
                "High-voltage floodlit T20 action featuring world-class power hitters, LED stumps, "
                "halftime pyrotechnics, and real-time match alert delivery through Amazon SNS."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-pavilion",
                    "name": "Corporate Pavilion Box",
                    "zone": "PV",
                    "price": 180.0,
                    "capacity": 50,
                    "remaining": 12,
                    "perks": "AC glass box, buffet snacks, dedicated entrance",
                },
                {
                    "tier_id": "tier-bowl",
                    "name": "Mid-Wicket Premium",
                    "zone": "MW",
                    "price": 75.0,
                    "capacity": 240,
                    "remaining": 91,
                    "perks": "Prime boundary view, shaded seating",
                },
                {
                    "tier_id": "tier-ga",
                    "name": "East Stand General",
                    "zone": "ES",
                    "price": 32.0,
                    "capacity": 400,
                    "remaining": 198,
                    "perks": "Electric crowd energy, digital scoreboard sightline",
                },
            ],
            "updates": [
                {
                    "update_id": "UPD-02",
                    "title": "Match Underway — Express Entry Active",
                    "message": "Fast-track QR lanes are open at East Gate 3 and Pavilion Gate 1.",
                    "created_at": now,
                }
            ],
            "created_at": now,
            "updated_at": now,
        },
        {
            "event_id": "EVT-BB-2026-03",
            "title": "Pro Hoops All-Star Showcase",
            "sport": "Basketball",
            "league": "Summit Basketball Association",
            "venue": "Velocity Arena",
            "city": "Chicago",
            "country": "USA",
            "event_date": future_date(18),
            "event_time": "20:00",
            "status": "ON_SALE",
            "featured": True,
            "registration_open": True,
            "teams": ["Eastern Select", "Western Velocity"],
            "banner_image": "/static/images/event-basketball.jpg",
            "description": (
                "An electrifying weekend featuring the 3v3 Invitational Qualifier, dunk contest, "
                "and headline All-Star clash on Velocity Arena's hardwood floor."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-courtside",
                    "name": "Courtside Floor Row A",
                    "zone": "CF",
                    "price": 410.0,
                    "capacity": 24,
                    "remaining": 7,
                    "perks": "Front-row floor seats, player tunnel access, VIP club",
                },
                {
                    "tier_id": "tier-lower",
                    "name": "Lower Arena Center",
                    "zone": "LA",
                    "price": 135.0,
                    "capacity": 180,
                    "remaining": 74,
                    "perks": "Optimal court angle, replay jumbotron view",
                },
                {
                    "tier_id": "tier-upper",
                    "name": "Upper Bowl Balcony",
                    "zone": "UB",
                    "price": 48.0,
                    "capacity": 320,
                    "remaining": 210,
                    "perks": "Value seating with full arena acoustics",
                },
            ],
            "updates": [
                {
                    "update_id": "UPD-03",
                    "title": "3v3 Qualifier Registration Open",
                    "message": "Amateur and collegiate squads can now register via the SportSphere Team Portal.",
                    "created_at": now,
                }
            ],
            "created_at": now,
            "updated_at": now,
        },
        {
            "event_id": "EVT-TN-2026-04",
            "title": "Grand Horizon Open — Semifinals",
            "sport": "Tennis",
            "league": "World Tour 1000",
            "venue": "Harbor Center Court",
            "city": "Melbourne",
            "country": "Australia",
            "event_date": future_date(24),
            "event_time": "16:00",
            "status": "ON_SALE",
            "featured": False,
            "registration_open": True,
            "teams": ["Top 4 Singles Semifinalists"],
            "banner_image": "/static/images/event-tennis.svg",
            "description": (
                "Championship outdoor hard-court tennis under golden-hour skies. "
                "Includes both men's and women's semifinal sessions plus doubles exhibition."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-baseline",
                    "name": "Baseline Club Box",
                    "zone": "BB",
                    "price": 240.0,
                    "capacity": 60,
                    "remaining": 26,
                    "perks": "Shaded baseline seats, refreshments voucher",
                },
                {
                    "tier_id": "tier-terrace",
                    "name": "Side Court Terrace",
                    "zone": "SC",
                    "price": 110.0,
                    "capacity": 220,
                    "remaining": 118,
                    "perks": "Reserved padded seats, court-side access",
                },
                {
                    "tier_id": "tier-grounds",
                    "name": "Grounds Pass",
                    "zone": "GP",
                    "price": 45.0,
                    "capacity": 350,
                    "remaining": 264,
                    "perks": "Access to outer show courts and big-screen lawn",
                },
            ],
            "updates": [],
            "created_at": now,
            "updated_at": now,
        },
        {
            "event_id": "EVT-MS-2026-05",
            "title": "Apex Night Grand Prix",
            "sport": "Motorsport",
            "league": "Formula Velocity World Series",
            "venue": "Marina Circuit",
            "city": "Singapore",
            "country": "Singapore",
            "event_date": future_date(32),
            "event_time": "20:30",
            "status": "ON_SALE",
            "featured": True,
            "registration_open": False,
            "teams": ["10 International Racing Teams"],
            "banner_image": "/static/images/event-motorsport.jpg",
            "description": (
                "62 blistering laps beneath 1,600 track floodlights. Feel the downforce through "
                "the harbor chicane with paddock tours and live timing screen access."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-paddock",
                    "name": "Paddock Club Suite",
                    "zone": "PC",
                    "price": 590.0,
                    "capacity": 30,
                    "remaining": 9,
                    "perks": "Pit-lane walk, telemetry wall, full hospitality",
                },
                {
                    "tier_id": "tier-turn1",
                    "name": "Turn 1 Grandstand",
                    "zone": "T1",
                    "price": 225.0,
                    "capacity": 200,
                    "remaining": 84,
                    "perks": "Direct view of overtaking zone and race start",
                },
                {
                    "tier_id": "tier-walkabout",
                    "name": "Circuit Walkabout Pass",
                    "zone": "CW",
                    "price": 88.0,
                    "capacity": 450,
                    "remaining": 312,
                    "perks": "Multi-zone viewing platforms & fan village concerts",
                },
            ],
            "updates": [],
            "created_at": now,
            "updated_at": now,
        },
        {
            "event_id": "EVT-AT-2026-06",
            "title": "Metro Skyline City Marathon",
            "sport": "Athletics",
            "league": "World Road Running Circuit",
            "venue": "Civic Boulevard Start Line",
            "city": "Berlin",
            "country": "Germany",
            "event_date": future_date(40),
            "event_time": "07:00",
            "status": "ON_SALE",
            "featured": False,
            "registration_open": True,
            "teams": ["Open Elite & Amateur Field"],
            "banner_image": "/static/images/event-marathon.jpg",
            "description": (
                "A fast, flat 42.2 km certified urban course welcoming elite pacers, "
                "club relays, and first-time marathoners alongside cheering spectator zones."
            ),
            "ticket_tiers": [
                {
                    "tier_id": "tier-finish",
                    "name": "Finish Line Grandstand",
                    "zone": "FL",
                    "price": 65.0,
                    "capacity": 160,
                    "remaining": 94,
                    "perks": "Reserved finish-gate seating, live split display",
                },
                {
                    "tier_id": "tier-cheer",
                    "name": "Spectator Cheer Zone",
                    "zone": "CZ",
                    "price": 18.0,
                    "capacity": 500,
                    "remaining": 402,
                    "perks": "Official course map, cowbell kit, hydration zone access",
                },
            ],
            "updates": [
                {
                    "update_id": "UPD-04",
                    "title": "Team Relay & Individual Registration Live",
                    "message": "Register your 4-runner corporate or club relay team before bibs sell out.",
                    "created_at": now,
                }
            ],
            "created_at": now,
            "updated_at": now,
        },
    ]

    users = [
        {
            "user_id": "USR-ORG-01",
            "name": "Jordan Blake",
            "email": "organizer@sportsphere.cloud",
            "password_hash": generate_password_hash("Organizer@2026"),
            "role": "organizer",
            "phone": "+1-555-0190",
            "favorite_sport": "Football",
            "created_at": now,
        },
        {
            "user_id": "USR-FAN-01",
            "name": "Alex Rivera",
            "email": "alex.fan@sportsphere.cloud",
            "password_hash": generate_password_hash("FanPass@2026"),
            "role": "fan",
            "phone": "+1-555-0142",
            "favorite_sport": "Cricket",
            "created_at": now,
        },
    ]

    bookings = [
        {
            "booking_id": "BKG-SEED0001",
            "ticket_code": "SSP-8F4A-21C9",
            "user_email": "alex.fan@sportsphere.cloud",
            "user_name": "Alex Rivera",
            "user_phone": "+1-555-0142",
            "event_id": "EVT-FB-2026-01",
            "event_title": "Continental Champions Cup Final",
            "sport": "Football",
            "venue": "Apex National Stadium",
            "event_date": future_date(12),
            "event_time": "19:45",
            "tier_id": "tier-lower",
            "tier_name": "Lower Bowl Sideline",
            "zone": "LB",
            "quantity": 2,
            "unit_price": 145.0,
            "service_fee": 14.5,
            "total_amount": 304.5,
            "status": "CONFIRMED",
            "payment_method": "Card •••• 4242 (Simulated)",
            "seats": ["LB-G18", "LB-G19"],
            "created_at": now,
            "updated_at": now,
        },
        {
            "booking_id": "BKG-SEED0002",
            "ticket_code": "SSP-3B7D-90E2",
            "user_email": "alex.fan@sportsphere.cloud",
            "user_name": "Alex Rivera",
            "user_phone": "+1-555-0142",
            "event_id": "EVT-CR-2026-02",
            "event_title": "Global T20 Twilight Showdown",
            "sport": "Cricket",
            "venue": "Emerald Bay Oval",
            "event_date": future_date(5),
            "event_time": "18:30",
            "tier_id": "tier-bowl",
            "tier_name": "Mid-Wicket Premium",
            "zone": "MW",
            "quantity": 1,
            "unit_price": 75.0,
            "service_fee": 3.75,
            "total_amount": 78.75,
            "status": "CONFIRMED",
            "payment_method": "UPI Express (Simulated)",
            "seats": ["MW-H09"],
            "created_at": now,
            "updated_at": now,
        },
    ]

    registrations = [
        {
            "registration_id": "REG-SEED0001",
            "event_id": "EVT-BB-2026-03",
            "event_title": "Pro Hoops All-Star Showcase",
            "team_name": "Lakefront Flyers 3x3",
            "sport": "Basketball",
            "category": "Men's Open 3v3",
            "captain_name": "Marcus Chen",
            "contact_email": "alex.fan@sportsphere.cloud",
            "contact_phone": "+1-555-0142",
            "roster_size": 4,
            "roster_names": "Marcus Chen, Devin Brooks, Lucas Diaz, Noah Patel",
            "seed_note": "2025 Midwest Regional Finalist",
            "status": "APPROVED",
            "user_email": "alex.fan@sportsphere.cloud",
            "created_at": now,
            "updated_at": now,
        },
        {
            "registration_id": "REG-SEED0002",
            "event_id": "EVT-AT-2026-06",
            "event_title": "Metro Skyline City Marathon",
            "team_name": "Striders Relay Club",
            "sport": "Athletics",
            "category": "4x10.5km Relay",
            "captain_name": "Elena Weber",
            "contact_email": "elena.weber@example.com",
            "contact_phone": "+49-555-0188",
            "roster_size": 4,
            "roster_names": "Elena Weber, Tomas Klein, Priya Nair, Samira Ali",
            "seed_note": "Target finish time 2:55",
            "status": "PENDING",
            "user_email": "elena.weber@example.com",
            "created_at": now,
            "updated_at": now,
        },
    ]

    notifications = [
        {
            "notification_id": "NTF-SEED0001",
            "event_type": "BOOKING_CONFIRMED",
            "subject": "SportSphere Booking Confirmed: SSP-8F4A-21C9",
            "message": "2x Lower Bowl Sideline tickets confirmed for Continental Champions Cup Final at Apex National Stadium.",
            "recipient": "alex.fan@sportsphere.cloud",
            "event_id": "EVT-FB-2026-01",
            "channel": "SNS_SIMULATED",
            "status": "DELIVERED_LOCAL",
            "sns_message_id": "local-sim-seed-0001",
            "created_at": now,
        },
        {
            "notification_id": "NTF-SEED0002",
            "event_type": "REGISTRATION_STATUS",
            "subject": "Team Approved: Lakefront Flyers 3x3",
            "message": "Your squad Lakefront Flyers 3x3 has been approved for Pro Hoops All-Star Showcase.",
            "recipient": "alex.fan@sportsphere.cloud",
            "event_id": "EVT-BB-2026-03",
            "channel": "SNS_SIMULATED",
            "status": "DELIVERED_LOCAL",
            "sns_message_id": "local-sim-seed-0002",
            "created_at": now,
        },
    ]

    subscriptions = [
        {
            "email": "alex.fan@sportsphere.cloud",
            "sport_interest": "Cricket",
            "status": "SUBSCRIBED_LOCAL",
            "created_at": now,
        }
    ]

    return {
        "events": events,
        "bookings": bookings,
        "registrations": registrations,
        "users": users,
        "notifications": notifications,
        "subscriptions": subscriptions,
    }


# ---------------------------------------------------------------------------
# Storage & SNS Abstraction (AWS DynamoDB/SNS vs Local Persistent JSON)
# ---------------------------------------------------------------------------


class SportSphereStore:
    """Unified repository switching cleanly between AWS DynamoDB/SNS and local JSON."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.mode = "local"
        self.mode_reason = "Initialized in local demo mode."
        self.dynamodb = None
        self.sns = None
        self.tables: dict[str, Any] = {}
        self.aws_connected = False
        self._ensure_local_file()
        self._initialize_backend()

    def _ensure_local_file(self) -> None:
        if not LOCAL_DB_PATH.exists():
            seed = build_seed_data()
            self._write_local(seed)

    def _read_local(self) -> dict[str, Any]:
        with self._lock:
            try:
                with LOCAL_DB_PATH.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (FileNotFoundError, json.JSONDecodeError):
                data = build_seed_data()
                self._write_local(data)
            for key in (
                "events",
                "bookings",
                "registrations",
                "users",
                "notifications",
                "subscriptions",
            ):
                data.setdefault(key, [])
            return data

    def _write_local(self, data: dict[str, Any]) -> None:
        with self._lock:
            INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix="sportsphere_", suffix=".tmp", dir=str(INSTANCE_DIR)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=2, ensure_ascii=False)
                os.replace(tmp_name, LOCAL_DB_PATH)
            except Exception:
                if os.path.exists(tmp_name):
                    os.remove(tmp_name)
                raise

    def _initialize_backend(self) -> None:
        if APP_MODE_CONFIG == "local":
            self.mode = "local"
            self.mode_reason = "APP_MODE is explicitly set to 'local'."
            logger.info("SportSphere running in LOCAL DEMO mode (%s)", LOCAL_DB_PATH)
            return

        boto_cfg = BotoConfig(
            region_name=AWS_REGION,
            connect_timeout=2,
            read_timeout=3,
            retries={"max_attempts": 1},
        )
        try:
            session_aws = boto3.Session(region_name=AWS_REGION)
            creds = session_aws.get_credentials()
            if creds is None:
                raise NoCredentialsError()

            ddb = session_aws.resource("dynamodb", config=boto_cfg)
            ddb_client = session_aws.client("dynamodb", config=boto_cfg)
            # Lightweight reachability check on the events table
            ddb_client.describe_table(TableName=TABLE_NAMES["events"])

            self.dynamodb = ddb
            self.tables = {k: ddb.Table(v) for k, v in TABLE_NAMES.items()}
            self.sns = session_aws.client("sns", config=boto_cfg)
            self.mode = "aws"
            self.aws_connected = True
            self.mode_reason = (
                f"Connected to Amazon DynamoDB ({AWS_REGION}) via Boto3 default credential chain."
            )
            logger.info(self.mode_reason)
        except Exception as exc:
            if APP_MODE_CONFIG == "aws":
                self.mode = "aws"
                self.aws_connected = False
                self.mode_reason = f"AWS mode requested but unavailable: {exc}"
                logger.error(self.mode_reason)
            else:
                self.mode = "local"
                self.aws_connected = False
                self.mode_reason = (
                    f"AWS resources not reachable ({type(exc).__name__}); "
                    "running safely in persistent local demo mode."
                )
                logger.warning(self.mode_reason)

    def _is_aws_ready(self) -> bool:
        return self.mode == "aws" and self.aws_connected and bool(self.tables)

    def _scan_table(self, key: str) -> list[dict[str, Any]]:
        if self._is_aws_ready():
            table = self.tables[key]
            items: list[dict[str, Any]] = []
            resp = table.scan()
            items.extend(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
                items.extend(resp.get("Items", []))
            return [from_dynamodb(i) for i in items]
        return copy.deepcopy(self._read_local().get(key, []))

    def _get_item(self, key: str, pk_name: str, pk_val: str) -> dict[str, Any] | None:
        if self._is_aws_ready():
            resp = self.tables[key].get_item(Key={pk_name: pk_val})
            item = resp.get("Item")
            return from_dynamodb(item) if item else None
        for row in self._read_local().get(key, []):
            if row.get(pk_name) == pk_val:
                return copy.deepcopy(row)
        return None

    def _put_item(self, key: str, pk_name: str, item: dict[str, Any]) -> dict[str, Any]:
        if self._is_aws_ready():
            self.tables[key].put_item(Item=to_dynamodb(item))
            return copy.deepcopy(item)
        with self._lock:
            data = self._read_local()
            rows = data.setdefault(key, [])
            for idx, existing in enumerate(rows):
                if existing.get(pk_name) == item.get(pk_name):
                    rows[idx] = copy.deepcopy(item)
                    break
            else:
                rows.append(copy.deepcopy(item))
            self._write_local(data)
            return copy.deepcopy(item)

    def _delete_item(self, key: str, pk_name: str, pk_val: str) -> bool:
        if self._is_aws_ready():
            self.tables[key].delete_item(Key={pk_name: pk_val})
            return True
        with self._lock:
            data = self._read_local()
            rows = data.get(key, [])
            new_rows = [r for r in rows if r.get(pk_name) != pk_val]
            if len(new_rows) == len(rows):
                return False
            data[key] = new_rows
            self._write_local(data)
            return True

    # ---- Events ----
    def list_events(self) -> list[dict[str, Any]]:
        events = self._scan_table("events")
        events.sort(key=lambda e: (e.get("event_date", ""), e.get("event_time", "")))
        return [compute_event_metrics(e) for e in events]

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        ev = self._get_item("events", "event_id", event_id)
        return compute_event_metrics(ev) if ev else None

    def save_event(self, event: dict[str, Any]) -> dict[str, Any]:
        clean = {
            k: v
            for k, v in event.items()
            if k
            not in (
                "total_capacity",
                "total_remaining",
                "tickets_sold",
                "min_price",
                "max_price",
                "occupancy_pct",
            )
        }
        saved = self._put_item("events", "event_id", clean)
        return compute_event_metrics(saved)

    def delete_event(self, event_id: str) -> bool:
        return self._delete_item("events", "event_id", event_id)

    # ---- Bookings ----
    def list_bookings(self) -> list[dict[str, Any]]:
        items = self._scan_table("bookings")
        items.sort(key=lambda b: b.get("created_at", ""), reverse=True)
        return items

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        return self._get_item("bookings", "booking_id", booking_id)

    def save_booking(self, booking: dict[str, Any]) -> dict[str, Any]:
        return self._put_item("bookings", "booking_id", booking)

    # ---- Registrations ----
    def list_registrations(self) -> list[dict[str, Any]]:
        items = self._scan_table("registrations")
        items.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return items

    def get_registration(self, registration_id: str) -> dict[str, Any] | None:
        return self._get_item("registrations", "registration_id", registration_id)

    def save_registration(self, reg: dict[str, Any]) -> dict[str, Any]:
        return self._put_item("registrations", "registration_id", reg)

    def delete_registration(self, registration_id: str) -> bool:
        return self._delete_item("registrations", "registration_id", registration_id)

    # ---- Users ----
    def list_users(self) -> list[dict[str, Any]]:
        return self._scan_table("users")

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        return self._get_item("users", "email", (email or "").strip().lower())

    def save_user(self, user: dict[str, Any]) -> dict[str, Any]:
        user["email"] = user["email"].strip().lower()
        return self._put_item("users", "email", user)

    # ---- Notifications & SNS ----
    def list_notifications(self) -> list[dict[str, Any]]:
        items = self._scan_table("notifications")
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def send_notification(
        self,
        event_type: str,
        subject: str,
        message: str,
        recipient: str = "all-subscribers",
        event_id: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        channel = "SNS_SIMULATED"
        status = "DELIVERED_LOCAL"
        sns_msg_id = f"local-sim-{uuid.uuid4().hex[:10]}"

        if self._is_aws_ready() and self.sns and SNS_TOPIC_ARN:
            channel = "AMAZON_SNS"
            try:
                resp = self.sns.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "recipient": {"DataType": "String", "StringValue": recipient},
                    },
                )
                sns_msg_id = resp.get("MessageId", "")
                status = "PUBLISHED"
            except (ClientError, BotoCoreError) as exc:
                status = "FAILED"
                sns_msg_id = ""
                logger.error("SNS publish failed: %s", exc)
        else:
            logger.info("[SNS SIMULATED] %s | %s -> %s", event_type, subject, recipient)

        record = {
            "notification_id": make_id("NTF"),
            "event_type": event_type,
            "subject": subject,
            "message": message,
            "recipient": recipient,
            "event_id": event_id,
            "channel": channel,
            "status": status,
            "sns_message_id": sns_msg_id,
            "created_at": now,
        }
        try:
            self._put_item("notifications", "notification_id", record)
        except (ClientError, BotoCoreError) as exc:
            logger.error("Failed to record notification history: %s", exc)
        return record

    def subscribe_email(self, email: str, sport_interest: str = "All Sports") -> dict[str, Any]:
        now = utc_now_iso()
        status = "SUBSCRIBED_LOCAL"
        if self._is_aws_ready() and self.sns and SNS_TOPIC_ARN:
            try:
                self.sns.subscribe(
                    TopicArn=SNS_TOPIC_ARN,
                    Protocol="email",
                    Endpoint=email,
                )
                status = "PENDING_EMAIL_CONFIRMATION"
            except (ClientError, BotoCoreError) as exc:
                logger.error("SNS subscribe failed: %s", exc)
                status = "FAILED"
        if not self._is_aws_ready():
            with self._lock:
                data = self._read_local()
                subs = data.setdefault("subscriptions", [])
                if not any(s.get("email") == email for s in subs):
                    subs.append(
                        {
                            "email": email,
                            "sport_interest": sport_interest,
                            "status": status,
                            "created_at": now,
                        }
                    )
                    self._write_local(data)

        notif = self.send_notification(
            event_type="SUBSCRIPTION",
            subject="Welcome to SportSphere Live Alerts",
            message=f"{email} subscribed to SportSphere match-day notifications ({sport_interest}).",
            recipient=email,
        )
        return {"email": email, "sport_interest": sport_interest, "status": status, "notification": notif}

    def diagnostics(self) -> dict[str, Any]:
        return {
            "app_mode_requested": APP_MODE_CONFIG,
            "active_mode": self.mode,
            "aws_connected": self.aws_connected,
            "region": AWS_REGION,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "sns_topic_arn": SNS_TOPIC_ARN if self.mode == "aws" else "(Local simulation active)",
            "tables": TABLE_NAMES,
            "local_storage_path": str(LOCAL_DB_PATH.name),
            "reason": self.mode_reason,
            "credential_source": "Boto3 default chain / IAM Instance Profile",
            "timestamp": utc_now_iso(),
        }


store = SportSphereStore()

# ---------------------------------------------------------------------------
# Auth Utilities & Context Processor
# ---------------------------------------------------------------------------


def current_user() -> dict[str, Any] | None:
    email = session.get("user_email")
    if not email:
        return None
    try:
        return store.get_user_by_email(email)
    except Exception:
        return None


def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Authentication required. Please sign in."}), 401
        return fn(*args, **kwargs)

    return wrapper


def organizer_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Organizer sign-in required."}), 401
        if user.get("role") != "organizer":
            return jsonify({"error": "Organizer privileges required for this action."}), 403
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals():
    user = None
    try:
        user = public_user(current_user())
    except Exception:
        user = None
    return {
        "current_user": user,
        "runtime_mode": store.mode,
        "aws_region": AWS_REGION,
        "allowed_sports": ALLOWED_SPORTS,
    }


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Resource not found."}), 404
    return render_template("events.html", not_found_message="The page you requested was not found."), 404


@app.errorhandler(ClientError)
def handle_aws_client_error(err):
    code = err.response.get("Error", {}).get("Code", "AWSClientError")
    logger.error("AWS ClientError: %s", err)
    return (
        jsonify(
            {
                "error": f"AWS service error ({code}). Verify IAM role permissions and table configuration.",
                "service_mode": store.mode,
            }
        ),
        502,
    )


@app.errorhandler(500)
def handle_500(err):
    logger.exception("Internal server error: %s", err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "An unexpected server error occurred."}), 500
    return "An unexpected server error occurred.", 500


# ---------------------------------------------------------------------------
# Frontend Page Routes
# ---------------------------------------------------------------------------


@app.route("/")
def page_home():
    return render_template("index.html")


@app.route("/events")
def page_events():
    return render_template("events.html")


@app.route("/events/<event_id>")
def page_event_detail(event_id: str):
    ev = store.get_event(event_id)
    if not ev:
        return render_template(
            "events.html", not_found_message=f"Event '{event_id}' could not be found."
        ), 404
    return render_template("event_detail.html", event_id=event_id, initial_event=ev)


@app.route("/tickets")
def page_tickets():
    return render_template("tickets.html")


@app.route("/register-team")
def page_register_team():
    return render_template("register_team.html")


@app.route("/admin")
def page_admin():
    return render_template("admin.html")


@app.route("/login")
def page_login():
    if current_user():
        next_url = request.args.get("next") or (
            url_for("page_admin")
            if current_user().get("role") == "organizer"
            else url_for("page_tickets")
        )
        return redirect(next_url)
    return render_template("login.html")


# ---------------------------------------------------------------------------
# Health & Summary APIs
# ---------------------------------------------------------------------------


@app.route("/api/health")
def api_health():
    return jsonify({"status": "ok", "service": "SportSphere", **store.diagnostics()})


@app.route("/api/stats")
def api_stats():
    events = store.list_events()
    bookings = store.list_bookings()
    registrations = store.list_registrations()
    confirmed = [b for b in bookings if b.get("status") == "CONFIRMED"]
    tickets_available = sum(e.get("total_remaining", 0) for e in events if e.get("status") in ("ON_SALE", "LIVE"))
    cities = sorted({e.get("city", "") for e in events if e.get("city")})
    sports = sorted({e.get("sport", "") for e in events if e.get("sport")})
    return jsonify(
        {
            "total_events": len(events),
            "live_events": sum(1 for e in events if e.get("status") == "LIVE"),
            "tickets_available": tickets_available,
            "tickets_sold": sum(safe_int(b.get("quantity")) for b in confirmed),
            "teams_registered": len(registrations),
            "venues_count": len({e.get("venue", "") for e in events if e.get("venue")}),
            "cities": cities,
            "sports": sports,
            "active_mode": store.mode,
        }
    )


# ---------------------------------------------------------------------------
# Auth APIs
# ---------------------------------------------------------------------------


@app.route("/api/auth/me")
def api_auth_me():
    user = current_user()
    return jsonify({"authenticated": bool(user), "user": public_user(user)})


@app.route("/api/auth/register", methods=["POST"])
def api_auth_register():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    phone = (payload.get("phone") or "").strip()
    favorite_sport = (payload.get("favorite_sport") or "Football").strip()

    if len(name) < 2:
        return jsonify({"error": "Please enter your full name."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please provide a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400
    if store.get_user_by_email(email):
        return jsonify({"error": "An account with this email already exists."}), 409

    user = {
        "user_id": make_id("USR"),
        "name": name,
        "email": email,
        "password_hash": generate_password_hash(password),
        "role": "fan",
        "phone": phone,
        "favorite_sport": favorite_sport if favorite_sport in ALLOWED_SPORTS else "Football",
        "created_at": utc_now_iso(),
    }
    store.save_user(user)
    session["user_email"] = email
    session["user_role"] = "fan"

    store.send_notification(
        event_type="ACCOUNT_CREATED",
        subject=f"Welcome to SportSphere, {name}!",
        message=f"Your SportSphere account ({email}) is ready for instant ticketing and tournament registrations.",
        recipient=email,
    )
    return jsonify({"message": "Account created successfully.", "user": public_user(user)}), 201


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = store.get_user_by_email(email)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_email"] = user["email"]
    session["user_role"] = user.get("role", "fan")
    return jsonify({"message": f"Welcome back, {user['name']}!", "user": public_user(user)})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify({"message": "Signed out successfully."})


# ---------------------------------------------------------------------------
# Events APIs (Full CRUD)
# ---------------------------------------------------------------------------


@app.route("/api/events", methods=["GET"])
def api_list_events():
    events = store.list_events()
    sport = (request.args.get("sport") or "").strip()
    city = (request.args.get("city") or "").strip()
    status = (request.args.get("status") or "").strip().upper()
    query = (request.args.get("q") or "").strip().lower()
    featured = (request.args.get("featured") or "").strip().lower()
    reg_open = (request.args.get("registration_open") or "").strip().lower()
    sort_by = (request.args.get("sort") or "date_asc").strip()

    if sport and sport.lower() != "all":
        events = [e for e in events if e.get("sport", "").lower() == sport.lower()]
    if city and city.lower() != "all":
        events = [e for e in events if e.get("city", "").lower() == city.lower()]
    if status and status != "ALL":
        events = [e for e in events if e.get("status", "").upper() == status]
    if featured in ("true", "1", "yes"):
        events = [e for e in events if e.get("featured")]
    if reg_open in ("true", "1", "yes"):
        events = [e for e in events if e.get("registration_open")]
    if query:
        events = [
            e
            for e in events
            if query in e.get("title", "").lower()
            or query in e.get("venue", "").lower()
            or query in e.get("city", "").lower()
            or query in e.get("sport", "").lower()
            or query in e.get("league", "").lower()
        ]

    if sort_by == "price_asc":
        events.sort(key=lambda e: e.get("min_price", 0))
    elif sort_by == "price_desc":
        events.sort(key=lambda e: e.get("min_price", 0), reverse=True)
    elif sort_by == "popular":
        events.sort(key=lambda e: e.get("tickets_sold", 0), reverse=True)
    else:
        events.sort(key=lambda e: (e.get("event_date", ""), e.get("event_time", "")))

    return jsonify({"events": events, "count": len(events)})


@app.route("/api/events/<event_id>", methods=["GET"])
def api_get_event(event_id: str):
    ev = store.get_event(event_id)
    if not ev:
        return jsonify({"error": "Event not found."}), 404
    regs = [r for r in store.list_registrations() if r.get("event_id") == event_id]
    ev["registrations_count"] = len(regs)
    ev["approved_teams"] = [
        {"team_name": r.get("team_name"), "category": r.get("category")}
        for r in regs
        if r.get("status") == "APPROVED"
    ]
    return jsonify({"event": ev})


def _sport_banner(sport: str) -> str:
    mapping = {
        "Football": "/static/images/event-football.jpg",
        "Cricket": "/static/images/event-cricket.jpg",
        "Basketball": "/static/images/event-basketball.jpg",
        "Tennis": "/static/images/event-tennis.svg",
        "Motorsport": "/static/images/event-motorsport.jpg",
        "Athletics": "/static/images/event-marathon.jpg",
    }
    return mapping.get(sport, "/static/images/hero-stadium.jpg")


def _normalize_tiers(raw_tiers: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_tiers, list) or not raw_tiers:
        raise ValueError("At least one ticket tier is required.")
    tiers: list[dict[str, Any]] = []
    for idx, t in enumerate(raw_tiers):
        name = (t.get("name") or "").strip()
        if not name:
            raise ValueError(f"Ticket tier #{idx + 1} needs a name.")
        price = safe_float(t.get("price"), -1)
        capacity = safe_int(t.get("capacity"), 0)
        remaining = t.get("remaining")
        remaining = capacity if remaining is None else safe_int(remaining, capacity)
        if price < 0:
            raise ValueError(f"Tier '{name}' must have a non-negative price.")
        if capacity <= 0:
            raise ValueError(f"Tier '{name}' must have capacity greater than 0.")
        remaining = max(0, min(remaining, capacity))
        zone = (t.get("zone") or re.sub(r"[^A-Z]", "", name.upper())[:2] or "GA")[:3]
        tiers.append(
            {
                "tier_id": (t.get("tier_id") or f"tier-{idx + 1}-{secrets.token_hex(2)}").strip(),
                "name": name,
                "zone": zone.upper(),
                "price": price,
                "capacity": capacity,
                "remaining": remaining,
                "perks": (t.get("perks") or "Standard stadium entry").strip(),
            }
        )
    return tiers


@app.route("/api/events", methods=["POST"])
@organizer_required
def api_create_event():
    payload = request.get_json(silent=True) or {}
    title = (payload.get("title") or "").strip()
    sport = (payload.get("sport") or "").strip()
    venue = (payload.get("venue") or "").strip()
    city = (payload.get("city") or "").strip()
    event_date = (payload.get("event_date") or "").strip()
    event_time = (payload.get("event_time") or "18:00").strip()

    if not title or not sport or not venue or not city or not event_date:
        return jsonify({"error": "Title, sport, venue, city, and event date are required."}), 400
    if sport not in ALLOWED_SPORTS:
        return jsonify({"error": f"Sport must be one of: {', '.join(ALLOWED_SPORTS)}."}), 400

    status = (payload.get("status") or "ON_SALE").upper()
    if status not in ALLOWED_EVENT_STATUSES:
        status = "ON_SALE"

    try:
        tiers = _normalize_tiers(payload.get("ticket_tiers"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    teams_raw = payload.get("teams") or []
    if isinstance(teams_raw, str):
        teams = [t.strip() for t in teams_raw.split(",") if t.strip()]
    else:
        teams = [str(t).strip() for t in teams_raw if str(t).strip()]

    now = utc_now_iso()
    event = {
        "event_id": make_id("EVT"),
        "title": title,
        "sport": sport,
        "league": (payload.get("league") or f"{sport} Championship Series").strip(),
        "venue": venue,
        "city": city,
        "country": (payload.get("country") or "").strip(),
        "event_date": event_date,
        "event_time": event_time,
        "status": status,
        "featured": bool(payload.get("featured", False)),
        "registration_open": bool(payload.get("registration_open", False)),
        "teams": teams,
        "banner_image": (payload.get("banner_image") or _sport_banner(sport)).strip(),
        "description": (payload.get("description") or f"Live {sport} action at {venue}, {city}.").strip(),
        "ticket_tiers": tiers,
        "updates": [],
        "created_at": now,
        "updated_at": now,
    }
    saved = store.save_event(event)
    store.send_notification(
        event_type="EVENT_PUBLISHED",
        subject=f"New Event Live: {title}",
        message=f"Tickets are now {status} for {title} ({sport}) at {venue}, {city} on {event_date} at {event_time}.",
        recipient="all-subscribers",
        event_id=saved["event_id"],
    )
    return jsonify({"message": "Event created and published.", "event": saved}), 201


@app.route("/api/events/<event_id>", methods=["PUT"])
@organizer_required
def api_update_event(event_id: str):
    existing = store.get_event(event_id)
    if not existing:
        return jsonify({"error": "Event not found."}), 404

    payload = request.get_json(silent=True) or {}
    for field in ("title", "league", "venue", "city", "country", "event_date", "event_time", "description", "banner_image"):
        if field in payload and payload[field] is not None:
            existing[field] = str(payload[field]).strip()
    if "sport" in payload and payload["sport"] in ALLOWED_SPORTS:
        existing["sport"] = payload["sport"]
    if "status" in payload and str(payload["status"]).upper() in ALLOWED_EVENT_STATUSES:
        existing["status"] = str(payload["status"]).upper()
    if "featured" in payload:
        existing["featured"] = bool(payload["featured"])
    if "registration_open" in payload:
        existing["registration_open"] = bool(payload["registration_open"])
    if "teams" in payload:
        teams_raw = payload["teams"]
        existing["teams"] = (
            [t.strip() for t in teams_raw.split(",") if t.strip()]
            if isinstance(teams_raw, str)
            else [str(t).strip() for t in teams_raw if str(t).strip()]
        )
    if "ticket_tiers" in payload:
        try:
            existing["ticket_tiers"] = _normalize_tiers(payload["ticket_tiers"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    existing["updated_at"] = utc_now_iso()
    saved = store.save_event(existing)
    return jsonify({"message": "Event updated successfully.", "event": saved})


@app.route("/api/events/<event_id>", methods=["DELETE"])
@organizer_required
def api_delete_event(event_id: str):
    if not store.get_event(event_id):
        return jsonify({"error": "Event not found."}), 404
    store.delete_event(event_id)
    return jsonify({"message": f"Event {event_id} deleted."})


@app.route("/api/events/<event_id>/updates", methods=["POST"])
@organizer_required
def api_add_event_update(event_id: str):
    event = store.get_event(event_id)
    if not event:
        return jsonify({"error": "Event not found."}), 404
    payload = request.get_json(silent=True) or {}
    title = (payload.get("title") or "").strip()
    message = (payload.get("message") or "").strip()
    if not title or not message:
        return jsonify({"error": "Update title and message are required."}), 400

    update_entry = {
        "update_id": make_id("UPD"),
        "title": title,
        "message": message,
        "created_at": utc_now_iso(),
    }
    updates = event.get("updates") or []
    updates.insert(0, update_entry)
    event["updates"] = updates[:20]
    event["updated_at"] = utc_now_iso()
    saved = store.save_event(event)
    notif = store.send_notification(
        event_type="MATCH_ALERT",
        subject=f"[{event['title']}] {title}",
        message=message,
        recipient=f"event:{event_id}",
        event_id=event_id,
    )
    return jsonify({"message": "Live update posted and alert dispatched.", "event": saved, "notification": notif}), 201


# ---------------------------------------------------------------------------
# Bookings APIs
# ---------------------------------------------------------------------------


@app.route("/api/bookings", methods=["GET"])
def api_list_bookings():
    user = current_user()
    scope = (request.args.get("scope") or "").lower()
    email_filter = (request.args.get("email") or "").strip().lower()
    code_filter = (request.args.get("ticket_code") or "").strip().upper()
    all_bookings = store.list_bookings()

    if code_filter:
        matched = [b for b in all_bookings if b.get("ticket_code", "").upper() == code_filter]
        return jsonify({"bookings": matched, "count": len(matched)})

    if scope == "all":
        if not user or user.get("role") != "organizer":
            return jsonify({"error": "Organizer privileges required to view all bookings."}), 403
        return jsonify({"bookings": all_bookings, "count": len(all_bookings)})

    if email_filter:
        if user and (user.get("role") == "organizer" or user["email"] == email_filter):
            filtered = [b for b in all_bookings if b.get("user_email", "").lower() == email_filter]
            return jsonify({"bookings": filtered, "count": len(filtered)})
        return jsonify({"error": "Sign in as that email owner or look up by ticket code."}), 403

    if not user:
        return jsonify({"bookings": [], "count": 0, "requires_auth": True})

    mine = [b for b in all_bookings if b.get("user_email", "").lower() == user["email"].lower()]
    return jsonify({"bookings": mine, "count": len(mine)})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
def api_get_booking(booking_id: str):
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    user = current_user()
    if user and (user.get("role") == "organizer" or user["email"] == booking.get("user_email")):
        return jsonify({"booking": booking})
    return jsonify({"error": "You are not authorized to view this booking."}), 403


@app.route("/api/bookings", methods=["POST"])
def api_create_booking():
    payload = request.get_json(silent=True) or {}
    user = current_user()

    event_id = (payload.get("event_id") or "").strip()
    tier_id = (payload.get("tier_id") or "").strip()
    quantity = safe_int(payload.get("quantity"), 0)
    buyer_name = (payload.get("user_name") or (user["name"] if user else "")).strip()
    buyer_email = (payload.get("user_email") or (user["email"] if user else "")).strip().lower()
    buyer_phone = (payload.get("user_phone") or (user.get("phone", "") if user else "")).strip()
    payment_method = (payload.get("payment_method") or "Card (Simulated Checkout)").strip()

    if not event_id or not tier_id:
        return jsonify({"error": "Event and ticket tier are required."}), 400
    if quantity < 1 or quantity > 10:
        return jsonify({"error": "Ticket quantity must be between 1 and 10 per order."}), 400
    if len(buyer_name) < 2:
        return jsonify({"error": "Please enter the ticket holder's full name."}), 400
    if not is_valid_email(buyer_email):
        return jsonify({"error": "Please provide a valid email for your e-ticket."}), 400

    with store._lock:
        event = store.get_event(event_id)
        if not event:
            return jsonify({"error": "Selected event was not found."}), 404
        if event.get("status") not in ("ON_SALE", "LIVE"):
            return jsonify({"error": f"Ticket sales are currently closed ({event.get('status')})."}), 400

        target_tier = None
        for t in event.get("ticket_tiers", []):
            if t.get("tier_id") == tier_id:
                target_tier = t
                break
        if not target_tier:
            return jsonify({"error": "Selected ticket tier does not exist."}), 404

        remaining = safe_int(target_tier.get("remaining"))
        if quantity > remaining:
            return jsonify({"error": f"Only {remaining} seat(s) left in {target_tier['name']}."}), 409

        sold_before = safe_int(target_tier.get("capacity")) - remaining
        seats = assign_seat_labels(target_tier.get("zone", "GA"), sold_before, quantity)
        target_tier["remaining"] = remaining - quantity

        if sum(safe_int(t.get("remaining")) for t in event["ticket_tiers"]) == 0:
            event["status"] = "SOLD_OUT"
        event["updated_at"] = utc_now_iso()
        store.save_event(event)

        unit_price = safe_float(target_tier.get("price"))
        subtotal = round(unit_price * quantity, 2)
        service_fee = round(subtotal * SERVICE_FEE_RATE, 2)
        total_amount = round(subtotal + service_fee, 2)
        now = utc_now_iso()

        booking = {
            "booking_id": make_id("BKG"),
            "ticket_code": make_ticket_code(),
            "user_email": buyer_email,
            "user_name": buyer_name,
            "user_phone": buyer_phone,
            "event_id": event["event_id"],
            "event_title": event["title"],
            "sport": event["sport"],
            "venue": event["venue"],
            "event_date": event["event_date"],
            "event_time": event["event_time"],
            "tier_id": target_tier["tier_id"],
            "tier_name": target_tier["name"],
            "zone": target_tier["zone"],
            "quantity": quantity,
            "unit_price": unit_price,
            "service_fee": service_fee,
            "total_amount": total_amount,
            "status": "CONFIRMED",
            "payment_method": payment_method,
            "seats": seats,
            "created_at": now,
            "updated_at": now,
        }
        store.save_booking(booking)

    notif = store.send_notification(
        event_type="BOOKING_CONFIRMED",
        subject=f"SportSphere Ticket Confirmed: {booking['ticket_code']}",
        message=(
            f"Hi {buyer_name}, your booking for {event['title']} is confirmed! "
            f"{quantity}x {target_tier['name']} ({', '.join(seats)}). "
            f"Total: ${total_amount:.2f}. Venue: {event['venue']} on {event['event_date']} {event['event_time']}."
        ),
        recipient=buyer_email,
        event_id=event_id,
    )
    return (
        jsonify(
            {
                "message": "Tickets booked successfully!",
                "booking": booking,
                "notification": notif,
            }
        ),
        201,
    )


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
def api_cancel_booking(booking_id: str):
    payload = request.get_json(silent=True) or {}
    user = current_user()
    ticket_code_verify = (payload.get("ticket_code") or "").strip().upper()

    with store._lock:
        booking = store.get_booking(booking_id)
        if not booking:
            return jsonify({"error": "Booking not found."}), 404

        authorized = False
        if user and (
            user.get("role") == "organizer"
            or user["email"].lower() == booking.get("user_email", "").lower()
        ):
            authorized = True
        elif ticket_code_verify and ticket_code_verify == booking.get("ticket_code", "").upper():
            authorized = True

        if not authorized:
            return jsonify({"error": "Not authorized to cancel this booking."}), 403
        if booking.get("status") == "CANCELLED":
            return jsonify({"error": "This booking is already cancelled."}), 400

        booking["status"] = "CANCELLED"
        booking["updated_at"] = utc_now_iso()
        store.save_booking(booking)

        # Restore ticket capacity
        event = store.get_event(booking.get("event_id", ""))
        if event:
            for t in event.get("ticket_tiers", []):
                if t.get("tier_id") == booking.get("tier_id"):
                    cap = safe_int(t.get("capacity"))
                    t["remaining"] = min(cap, safe_int(t.get("remaining")) + safe_int(booking.get("quantity")))
                    break
            if event.get("status") == "SOLD_OUT":
                event["status"] = "ON_SALE"
            event["updated_at"] = utc_now_iso()
            store.save_event(event)

    notif = store.send_notification(
        event_type="BOOKING_CANCELLED",
        subject=f"SportSphere Booking Cancelled: {booking['ticket_code']}",
        message=(
            f"Booking {booking['ticket_code']} for {booking['event_title']} "
            f"({booking['quantity']}x {booking['tier_name']}) has been cancelled and seats released."
        ),
        recipient=booking["user_email"],
        event_id=booking["event_id"],
    )
    return jsonify({"message": "Booking cancelled and seats restored.", "booking": booking, "notification": notif})


# ---------------------------------------------------------------------------
# Athlete / Team Registration APIs
# ---------------------------------------------------------------------------


@app.route("/api/registrations", methods=["GET"])
def api_list_registrations():
    user = current_user()
    scope = (request.args.get("scope") or "").lower()
    event_id = (request.args.get("event_id") or "").strip()
    regs = store.list_registrations()

    if event_id:
        regs = [r for r in regs if r.get("event_id") == event_id]

    if scope == "all":
        if not user or user.get("role") != "organizer":
            return jsonify({"error": "Organizer access required."}), 403
        return jsonify({"registrations": regs, "count": len(regs)})

    if user and user.get("role") == "organizer":
        return jsonify({"registrations": regs, "count": len(regs)})

    if user:
        mine = [
            r
            for r in regs
            if r.get("user_email", "").lower() == user["email"].lower()
            or r.get("contact_email", "").lower() == user["email"].lower()
        ]
        return jsonify({"registrations": mine, "count": len(mine)})

    # Public summary only exposes non-PII approved entries
    public_list = [
        {
            "registration_id": r["registration_id"],
            "event_id": r["event_id"],
            "event_title": r["event_title"],
            "team_name": r["team_name"],
            "sport": r["sport"],
            "category": r["category"],
            "roster_size": r["roster_size"],
            "status": r["status"],
        }
        for r in regs
        if r.get("status") == "APPROVED"
    ]
    return jsonify({"registrations": public_list, "count": len(public_list), "public_view": True})


@app.route("/api/registrations", methods=["POST"])
def api_create_registration():
    payload = request.get_json(silent=True) or {}
    user = current_user()

    event_id = (payload.get("event_id") or "").strip()
    team_name = (payload.get("team_name") or "").strip()
    category = (payload.get("category") or "Open Division").strip()
    captain_name = (payload.get("captain_name") or (user["name"] if user else "")).strip()
    contact_email = (payload.get("contact_email") or (user["email"] if user else "")).strip().lower()
    contact_phone = (payload.get("contact_phone") or (user.get("phone", "") if user else "")).strip()
    roster_size = safe_int(payload.get("roster_size"), 1)
    roster_names = (payload.get("roster_names") or "").strip()
    seed_note = (payload.get("seed_note") or "").strip()

    if not event_id:
        return jsonify({"error": "Please choose a tournament/event."}), 400
    event = store.get_event(event_id)
    if not event:
        return jsonify({"error": "Selected event does not exist."}), 404
    if not event.get("registration_open"):
        return jsonify({"error": "Team/athlete registration is not open for this event."}), 400
    if len(team_name) < 2:
        return jsonify({"error": "Team or athlete name is required."}), 400
    if len(captain_name) < 2:
        return jsonify({"error": "Captain or primary contact name is required."}), 400
    if not is_valid_email(contact_email):
        return jsonify({"error": "Valid contact email is required."}), 400
    if roster_size < 1 or roster_size > 30:
        return jsonify({"error": "Roster size must be between 1 and 30."}), 400

    now = utc_now_iso()
    reg = {
        "registration_id": make_id("REG"),
        "event_id": event["event_id"],
        "event_title": event["title"],
        "team_name": team_name,
        "sport": event["sport"],
        "category": category,
        "captain_name": captain_name,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "roster_size": roster_size,
        "roster_names": roster_names,
        "seed_note": seed_note,
        "status": "PENDING",
        "user_email": user["email"] if user else contact_email,
        "created_at": now,
        "updated_at": now,
    }
    store.save_registration(reg)
    notif = store.send_notification(
        event_type="REGISTRATION_SUBMITTED",
        subject=f"Registration Received: {team_name}",
        message=f"{team_name} ({roster_size} athlete(s), {category}) submitted registration for {event['title']}. Status: PENDING review.",
        recipient=contact_email,
        event_id=event_id,
    )
    return (
        jsonify(
            {
                "message": "Team registration submitted for organizer review!",
                "registration": reg,
                "notification": notif,
            }
        ),
        201,
    )


@app.route("/api/registrations/<registration_id>/status", methods=["PUT"])
@organizer_required
def api_update_registration_status(registration_id: str):
    reg = store.get_registration(registration_id)
    if not reg:
        return jsonify({"error": "Registration not found."}), 404
    payload = request.get_json(silent=True) or {}
    new_status = (payload.get("status") or "").strip().upper()
    if new_status not in ("PENDING", "APPROVED", "REJECTED"):
        return jsonify({"error": "Status must be PENDING, APPROVED, or REJECTED."}), 400

    reg["status"] = new_status
    reg["updated_at"] = utc_now_iso()
    store.save_registration(reg)

    notif = store.send_notification(
        event_type="REGISTRATION_STATUS",
        subject=f"Registration {new_status}: {reg['team_name']}",
        message=f"Update for {reg['team_name']} in {reg['event_title']}: your entry status is now {new_status}.",
        recipient=reg["contact_email"],
        event_id=reg["event_id"],
    )
    return jsonify({"message": f"Registration marked {new_status}.", "registration": reg, "notification": notif})


@app.route("/api/registrations/<registration_id>", methods=["DELETE"])
@login_required
def api_delete_registration(registration_id: str):
    reg = store.get_registration(registration_id)
    if not reg:
        return jsonify({"error": "Registration not found."}), 404
    user = current_user()
    if user["role"] != "organizer" and user["email"].lower() != reg.get("user_email", "").lower():
        return jsonify({"error": "Not authorized to delete this registration."}), 403
    store.delete_registration(registration_id)
    return jsonify({"message": f"Registration {registration_id} removed."})


# ---------------------------------------------------------------------------
# Notifications & SNS Broadcast APIs
# ---------------------------------------------------------------------------


@app.route("/api/notifications", methods=["GET"])
@organizer_required
def api_list_notifications():
    items = store.list_notifications()
    return jsonify({"notifications": items[:100], "count": len(items), "mode": store.mode})


@app.route("/api/notifications/broadcast", methods=["POST"])
@organizer_required
def api_broadcast_notification():
    payload = request.get_json(silent=True) or {}
    subject = (payload.get("subject") or "").strip()
    message = (payload.get("message") or "").strip()
    event_id = (payload.get("event_id") or "").strip()
    recipient = (payload.get("recipient") or "all-subscribers").strip()

    if len(subject) < 3 or len(message) < 5:
        return jsonify({"error": "Broadcast subject and message are required."}), 400

    notif = store.send_notification(
        event_type="MATCH_ALERT",
        subject=subject,
        message=message,
        recipient=recipient,
        event_id=event_id,
    )
    return jsonify({"message": "Notification dispatched via SNS pipeline.", "notification": notif}), 201


@app.route("/api/notifications/subscribe", methods=["POST"])
def api_subscribe_notifications():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    sport_interest = (payload.get("sport_interest") or "All Sports").strip()
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    result = store.subscribe_email(email, sport_interest)
    return jsonify({"message": "Subscribed to SportSphere live alerts!", **result}), 201


# ---------------------------------------------------------------------------
# Admin Analytics & Diagnostics API
# ---------------------------------------------------------------------------


@app.route("/api/admin/overview", methods=["GET"])
@organizer_required
def api_admin_overview():
    events = store.list_events()
    bookings = store.list_bookings()
    registrations = store.list_registrations()
    notifications = store.list_notifications()

    confirmed = [b for b in bookings if b.get("status") == "CONFIRMED"]
    total_revenue = round(sum(safe_float(b.get("total_amount")) for b in confirmed), 2)
    tickets_sold = sum(safe_int(b.get("quantity")) for b in confirmed)
    pending_regs = sum(1 for r in registrations if r.get("status") == "PENDING")

    revenue_by_sport: dict[str, float] = {s: 0.0 for s in ALLOWED_SPORTS}
    for b in confirmed:
        sp = b.get("sport", "Other")
        revenue_by_sport[sp] = round(revenue_by_sport.get(sp, 0.0) + safe_float(b.get("total_amount")), 2)

    capacity_by_event = [
        {
            "event_id": e["event_id"],
            "title": e["title"],
            "sport": e["sport"],
            "sold": e["tickets_sold"],
            "capacity": e["total_capacity"],
            "occupancy_pct": e["occupancy_pct"],
        }
        for e in events
    ]

    return jsonify(
        {
            "kpis": {
                "total_events": len(events),
                "active_events": sum(1 for e in events if e.get("status") in ("ON_SALE", "LIVE")),
                "total_revenue": total_revenue,
                "tickets_sold": tickets_sold,
                "confirmed_bookings": len(confirmed),
                "total_registrations": len(registrations),
                "pending_registrations": pending_regs,
                "notifications_sent": len(notifications),
            },
            "revenue_by_sport": revenue_by_sport,
            "capacity_by_event": capacity_by_event,
            "diagnostics": store.diagnostics(),
        }
    )


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    logger.info("Starting SportSphere on http://127.0.0.1:%s (mode=%s)", port, store.mode)
    app.run(host="0.0.0.0", port=port, debug=debug)
