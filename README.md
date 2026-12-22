# SportSphere — Cloud-Based Sports Event Management and Ticketing Platform

## 1. Project Overview
**SportSphere** is a full-stack, cloud-native sports event management, live ticketing, and tournament team registration platform built with **Python (Flask)**, **Boto3**, **HTML5/CSS3/JavaScript**, and **AWS** (**Amazon DynamoDB**, **Amazon EC2**, **AWS IAM Roles & Instance Profiles**, and **Amazon SNS**).

It runs seamlessly in two clearly separated modes:
- **AWS Mode (`APP_MODE=aws` or auto-detected):** Persists all events, bookings, team registrations, users, and notifications in **Amazon DynamoDB**, sends real-time notifications through **Amazon SNS**, and authenticates using the attached **EC2 IAM Instance Profile** via Boto3's default credential provider chain (zero hardcoded credentials).
- **Local Demo Mode (`APP_MODE=local` or automatic fallback):** Persists all records in `instance/demo_data.json` across restarts and simulates Amazon SNS notifications with full delivery logging so the entire application can be tested locally without AWS credentials.

---

## 2. Problem Statement
As sports events grow in scale and complexity, managing registrations, ticket sales, and event logistics manually becomes demanding and inefficient. Traditional local setups fail to handle peak match-day traffic, lack real-time notifications, and suffer from security vulnerabilities or deployment bottlenecks. SportSphere solves this with automated online bookings, interactive stadium zone selection, team registration approvals, least-privilege IAM security, and real-time SNS alerts.

---

## 3. Key Features
- **Live Sports Event Marketplace:** Search and filter events by sport, city, status (`ON_SALE`, `LIVE`, `SOLD_OUT`), and price/popularity.
- **Interactive Stadium Zone & Tier Booking:** Visual stadium seating map, real-time seat inventory checks, dynamic 5% booking fee calculation, oversell prevention, automatic seat label assignment (e.g., `LB-G18`), and instant e-ticket generation with QR-style pass codes (`SSP-XXXX-XXXX`).
- **Digital E-Tickets & Verification:** View account passes, print passes, look up any booking by ticket code, and cancel bookings (automatically restoring seat capacity to the event tier).
- **Athlete & Team Registration Portal:** Squads submit rosters for open tournaments (`registration_open=True`) and track `PENDING` / `APPROVED` / `REJECTED` statuses.
- **Organizer & Cloud Ops Console (`/admin`):**
  - Revenue by sport and stadium capacity occupancy analytics.
  - Full **CRUD** for sports events and multi-tier ticket inventory.
  - Ticket bookings ledger with cancellation controls.
  - Team registration approval/rejection workflow.
  - Live match-day update publisher and custom **Amazon SNS** broadcast console.
  - AWS Runtime Diagnostics panel showing active mode, region, table names, and IAM credential chain status.
- **Authentication & Role Separation:** Password hashing via Werkzeug (`fan` and `organizer` roles).

---

## 4. Technology Stack
| Layer | Technology |
| --- | --- |
| Backend | Python 3.12, Flask 3, Gunicorn |
| Cloud SDK | Boto3 & Botocore (default credential provider chain) |
| Frontend | HTML5, CSS3, Vanilla JavaScript (responsive) |
| Database (AWS) | Amazon DynamoDB (PAY_PER_REQUEST) |
| Database (Local Demo) | Persistent JSON (`instance/demo_data.json`) |
| Notifications | Amazon SNS (local simulation fallback) |
| Compute / Hosting | Amazon EC2 (Linux + Gunicorn + Nginx) |
| Security | AWS IAM Roles & EC2 Instance Profiles |

---

## 5. Project Folder Structure
```text
sportsphere/
├── app.py                     # Complete single-file Flask + Boto3 backend
├── requirements.txt           # Python dependencies
├── .env.example               # Non-secret environment configuration template
├── .gitignore
├── README.md
├── deploy/
│   ├── iam_policy.json        # Least-privilege IAM policy for EC2 instance profile
│   └── setup_aws_cli.sh       # AWS CLI script to create DynamoDB tables & SNS topic
├── templates/
│   ├── base.html
│   ├── index.html             # Hero landing page & featured events
│   ├── events.html            # Filterable events directory
│   ├── event_detail.html      # Stadium zone selector & ticket checkout
│   ├── tickets.html           # Digital e-tickets & code verification
│   ├── register_team.html     # Team & athlete registration portal
│   ├── admin.html             # Organizer CRUD, analytics & SNS console
│   └── login.html             # Sign in & fan account registration
├── static/
│   ├── css/style.css          # Responsive stadium-inspired design system
│   ├── js/script.js           # API integration, charts, modals, QR generator
│   └── images/                # Sports event & stadium visuals
└── instance/
    └── demo_data.json         # Persistent local demo storage (auto-seeded)
```

---

## 6. Application Architecture
```text
[ Fan / Athlete / Organizer Browser ]
                 │
                 ▼  HTTPS (80/443)
          [ Nginx Reverse Proxy ]
                 │
                 ▼  localhost:5000
      [ Amazon EC2 — Flask + Gunicorn ]
       ├── Attached IAM Instance Profile (no hardcoded keys)
       ├── Boto3 DynamoDB Resource ──► [ Amazon DynamoDB (5 tables) ]
       └── Boto3 SNS Client        ──► [ Amazon SNS Topic ] ──► Email / SMS Alerts
```

---

## 7. Amazon DynamoDB Table Design
All tables use **On-Demand (`PAY_PER_REQUEST`)** billing mode to absorb peak match-day traffic spikes.

| Table Name (env var) | Partition Key | Key Type | Key Attributes |
| --- | --- | --- | --- |
| `SportSphere_Events` (`SPORTSPHERE_EVENTS_TABLE`) | `event_id` | String | `title`, `sport`, `league`, `venue`, `city`, `event_date`, `event_time`, `status`, `featured`, `registration_open`, `teams`, `ticket_tiers`, `updates` |
| `SportSphere_Bookings` (`SPORTSPHERE_BOOKINGS_TABLE`) | `booking_id` | String | `ticket_code`, `user_email`, `user_name`, `event_id`, `tier_id`, `quantity`, `unit_price`, `service_fee`, `total_amount`, `status`, `seats` |
| `SportSphere_Registrations` (`SPORTSPHERE_REGISTRATIONS_TABLE`) | `registration_id` | String | `event_id`, `team_name`, `sport`, `category`, `captain_name`, `contact_email`, `roster_size`, `roster_names`, `status` |
| `SportSphere_Users` (`SPORTSPHERE_USERS_TABLE`) | `email` | String | `user_id`, `name`, `password_hash`, `role`, `phone`, `favorite_sport` |
| `SportSphere_Notifications` (`SPORTSPHERE_NOTIFICATIONS_TABLE`) | `notification_id` | String | `event_type`, `subject`, `message`, `recipient`, `event_id`, `channel`, `status`, `sns_message_id` |

### Create DynamoDB Tables via AWS CLI
Run the included provisioning script (using an authorized IAM Role/SSO CLI session):
```bash
chmod +x deploy/setup_aws_cli.sh
AWS_REGION=us-east-1 ./deploy/setup_aws_cli.sh
```
Or create an individual table directly:
```bash
aws dynamodb create-table \
  --region us-east-1 \
  --table-name SportSphere_Events \
  --attribute-definitions AttributeName=event_id,AttributeType=S \
  --key-schema AttributeName=event_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST
```
Repeat for `SportSphere_Bookings` (`booking_id`), `SportSphere_Registrations` (`registration_id`), `SportSphere_Users` (`email`), and `SportSphere_Notifications` (`notification_id`).

---

## 8. AWS IAM Role & Least-Privilege Policy
Never embed AWS access keys or secret keys in code, `.env`, or frontend files.
1. Create an IAM Policy using [`deploy/iam_policy.json`](deploy/iam_policy.json) (replace `AWS_REGION` and `AWS_ACCOUNT_ID`).
2. Create an IAM Role named `SportSphereEC2Role` with trusted entity **AWS Service → EC2**.
3. Attach the least-privilege policy to `SportSphereEC2Role`.
4. Attach the role as the **IAM Instance Profile** on your EC2 instance.

Permissions granted:
- DynamoDB: `DescribeTable`, `GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Scan`, `Query` on the 5 `SportSphere_*` tables only.
- SNS: `Publish`, `Subscribe`, `GetTopicAttributes` on the `SportSphereNotifications` topic ARN only.

---

## 9. Amazon SNS Topic Configuration
1. Create a standard SNS topic named `SportSphereNotifications` (or via `deploy/setup_aws_cli.sh`).
2. Copy the returned `TopicArn` into the `SNS_TOPIC_ARN` environment variable on EC2.
3. Events published automatically by SportSphere:
   - `EVENT_PUBLISHED` — When an organizer publishes a new event.
   - `BOOKING_CONFIRMED` — When a fan confirms a ticket purchase.
   - `BOOKING_CANCELLED` — When a booking is cancelled and seats are restored.
   - `REGISTRATION_SUBMITTED` — When a team/athlete registers for a tournament.
   - `REGISTRATION_STATUS` — When an organizer approves/rejects a team entry.
   - `MATCH_ALERT` — Live match-day updates and custom organizer broadcasts.
   - `SUBSCRIPTION` — Fan alert sign-ups.

---

## 10. Environment Variables (Non-Secret Only)
| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_MODE` | `auto` | `auto`, `aws`, or `local` |
| `AWS_REGION` | `us-east-1` | Region for DynamoDB & SNS |
| `PORT` | `5000` | Server port |
| `SECRET_KEY` | Random on boot | Flask session signing key (set explicitly in prod) |
| `SNS_TOPIC_ARN` | *(empty)* | Amazon SNS Topic ARN |
| `SPORTSPHERE_EVENTS_TABLE` | `SportSphere_Events` | DynamoDB events table |
| `SPORTSPHERE_BOOKINGS_TABLE` | `SportSphere_Bookings` | DynamoDB bookings table |
| `SPORTSPHERE_REGISTRATIONS_TABLE` | `SportSphere_Registrations` | DynamoDB registrations table |
| `SPORTSPHERE_USERS_TABLE` | `SportSphere_Users` | DynamoDB users table |
| `SPORTSPHERE_NOTIFICATIONS_TABLE` | `SportSphere_Notifications` | DynamoDB notifications table |

---

## 11. Local Installation & Execution
```powershell
# 1. Create and activate virtual environment (Windows PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the application (auto-falls back to persistent local demo mode)
python app.py
```
Open **http://127.0.0.1:5000** in your browser.

### Demo Accounts (Local Testing)
- **Fan:** `alex.fan@sportsphere.cloud` / `FanPass@2026`
- **Organizer:** `organizer@sportsphere.cloud` / `Organizer@2026`

*(Passwords are securely hashed with Werkzeug in `instance/demo_data.json`.)*

---

## 12. AWS EC2 Deployment Steps
1. Launch an **Amazon Linux 2023** or **Ubuntu 22.04/24.04** `t3.small` (or larger) EC2 instance.
2. Attach the `SportSphereEC2Role` **IAM Instance Profile** to the instance.
3. Configure Security Group inbound rules: SSH (`22` from your IP), HTTP (`80`), HTTPS (`443`).
4. Install Python 3, pip, git, and Nginx on EC2, then deploy SportSphere:
   ```bash
   sudo dnf install -y python3 python3-pip git nginx   # Amazon Linux 2023
   git clone <your-repo-url> /opt/sportsphere
   cd /opt/sportsphere
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
5. Create `/opt/sportsphere/.env` with non-secret variables (`APP_MODE=aws`, `AWS_REGION`, `SNS_TOPIC_ARN`, `SECRET_KEY`, table names).
6. Run with Gunicorn via `systemd`:
   ```ini
   [Unit]
   Description=SportSphere Flask Application
   After=network.target

   [Service]
   User=ec2-user
   WorkingDirectory=/opt/sportsphere
   EnvironmentFile=/opt/sportsphere/.env
   ExecStart=/opt/sportsphere/.venv/bin/gunicorn --workers 3 --bind 127.0.0.1:5000 app:app
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
7. Proxy port `80` to `http://127.0.0.1:5000` in Nginx and enable TLS with Certbot/ACM.

---

## 13. Testing Instructions
- **Smoke & API verification:** Visit `/api/health`, `/api/stats`, and `/api/events`.
- **End-to-end ticket booking:** Open an event → pick a seating zone → confirm booking → verify e-ticket code appears in `/tickets` and seat count decreases.
- **Cancellation & seat restoration:** Cancel the ticket in `/tickets` → confirm seat inventory increases back on the event detail page.
- **Team registration & approval:** Submit a team at `/register-team` → sign in as Organizer at `/admin` → approve team → confirm status update and SNS notification log entry.
- **Persistence check:** Restart `python app.py` and confirm created bookings, events, and registrations remain intact in `instance/demo_data.json`.
- **Note:** Real AWS DynamoDB and SNS calls require provisioned AWS resources and an authorized IAM role; local testing validates local demo persistence and simulated SNS pipelines.
