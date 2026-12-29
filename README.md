# SebaSetu Backend

SebaSetu is a healthcare system for hospitals with more than one branch.
Patients book doctors, follow their serial live and read their test reports online.
The hospital manages queues, doctor leave, lab tests, bills, refunds and reports in one place.

**Built with:** Python, Django REST Framework, PostgreSQL, JWT login, Vercel

## Contents

1. [Links](#links)
2. [Login credentials](#login-credentials)
3. [Features](#features)
4. [Run on your computer](#run-on-your-computer)
5. [Environment variables](#environment-variables)
6. [Project structure](#project-structure)
7. [Run the tests](#run-the-tests)

## Links

| | |
|---|---|
| Live website | https://shebasetu-frontend.vercel.app |
| API documentation | https://shebasetu-backend.vercel.app/api/swagger/ |
| Frontend repository | https://github.com/ashrafulX/shebasetu-frontend |

## Login credentials

Sign in on the [live website](https://shebasetu-frontend.vercel.app/login).

**Password for every account:** `Admin@123`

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

## Features

| Who | What they can do |
|---|---|
| Patient | Book, change or cancel an appointment, follow the live serial, read test reports |
| Staff | Register patients, check them in, manage the queue, order tests |
| Doctor | Call the next patient, write prescriptions, order tests, take leave |
| Lab | Collect samples, enter results, approve reports |
| Accountant | Take payments, give discounts and refunds, see money reports |
| Admin | Manage doctors, their times and test prices, see reports of all branches |

## Run on your computer

You need Git and Python 3.12 or newer.

**1. Clone the project**

```bash
git clone https://github.com/ashrafulX/shebasetu-backend.git
cd shebasetu-backend
```

**2. Create a virtual environment and the `.env` file**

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

**3. Install the packages and prepare the database**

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

> `seed_demo` makes separate accounts for your computer, for example
> `super.demo@sebasetu.com` with password `DemoPass123!`.

## Environment variables

| Name | Meaning |
|---|---|
| `SECRET_KEY` | Signs the login tokens. `.env.example` has one you can use on your computer |
| `DEBUG` | `True` only on your own computer |
| `DATABASE_URL` | SQLite by default. Set a PostgreSQL address to use PostgreSQL |
| `FRONTEND_URL` | Address of the frontend that may call this API |

## Project structure

| Folder | What is inside |
|---|---|
| `users` | Accounts and roles |
| `clinic` | Clinics, branches, doctors, their times and leave |
| `patient` | Patient records and history |
| `appointment` | Booking, queue and prescriptions |
| `diagnostic` | Tests, samples, results and reports |
| `billing` | Bills, payments and refunds |
| `notification` | Messages to patients and employees |
| `analytics` | Management reports |
| `audit` | Record of who changed what |
| `api` | Shared API code and routes |

## Run the tests

```bash
python manage.py test
```
