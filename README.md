# SebaSetu Backend

SebaSetu is a healthcare system for hospitals with more than one branch.
Patients book doctors, follow their serial live and read their test reports online.
The hospital manages queues, doctor leave, lab tests, bills, refunds and reports in one place.
Built with Django REST Framework, PostgreSQL and JWT login.

## Links

| | |
|---|---|
| Live website | https://shebasetu-frontend.vercel.app |
| API documentation | https://shebasetu-backend.vercel.app/api/swagger/ |
| Frontend repository | https://github.com/ashrafulX/shebasetu-frontend |

## Login credentials

Use these on the [live website](https://shebasetu-frontend.vercel.app/login). Password for every account: `Admin@123`

| Role | Name | Email |
|---|---|---|
| Admin | Ashraful Islam | `admin@sebasetu.com` |
| Staff | Sadia Afrin | `staff@sebasetu.com` |
| Doctor (Cardiology) | Dr. Farhana Rahman | `farhana.rahman@sebasetu.com` |
| Doctor (Internal Medicine) | Dr. Mahmud Hasan | `mahmud.hasan@sebasetu.com` |
| Doctor (Gynecology) | Dr. Nusrat Jahan | `nusrat.jahan@sebasetu.com` |
| Doctor (Pediatrics) | Dr. Tanvir Ahmed | `tanvir.ahmed@sebasetu.com` |
| Doctor (Dermatology) | Dr. Sharmin Akter | `sharmin.akter@sebasetu.com` |
| Doctor (Orthopedics) | Dr. Kamrul Islam | `kamrul.islam@sebasetu.com` |
| Patient | Rahim Uddin | `patient@sebasetu.com` |
| Patient | Ayesha Siddika | `ayesha.siddika@sebasetu.com` |
| Patient | Sohel Rana | `sohel.rana@sebasetu.com` |
| Patient | Mim Akter | `mim.akter@sebasetu.com` |

All people and medical records here are fictional.

## Run on your computer

You need Git and Python 3.12 or newer.

**1. Clone the project**

```bash
git clone https://github.com/ashrafulX/shebasetu-backend.git
cd shebasetu-backend
```

**2. Create a virtual environment**

Windows:

```bash
python -m venv .venv
.venv\Scripts\activate
copy .env.example .env
```

macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
cp .env.example .env
```

**3. Install and prepare the database**

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
```

**4. Start the server**

```bash
python manage.py runserver
```

Open http://localhost:8000/api/swagger/

It uses SQLite, so no database server is needed. For PostgreSQL, set `DATABASE_URL` in `.env`.

`seed_demo` makes separate accounts for your computer, for example `super.demo@sebasetu.com` with password `DemoPass123!`.

## Run the tests

```bash
python manage.py test
```
