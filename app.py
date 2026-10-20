
from __future__ import annotations

import io
import os
import re
import shutil
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import wraps
from urllib.parse import quote

import requests
from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from flask_sqlalchemy import SQLAlchemy
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from sqlalchemy import Date, TypeDecorator, cast, func, or_
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
os.makedirs(INSTANCE_DIR, exist_ok=True)

app = Flask(__name__, instance_path=INSTANCE_DIR, instance_relative_config=True)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "change-this-secret-key")
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv(
    "DATABASE_URL",
    f"sqlite:///{os.path.join(INSTANCE_DIR, 'language_center.sqlite3')}",
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["APP_NAME"] = os.getenv("APP_NAME", "SYNONYME PRIVE")
app.config["COMPANY_NAME"] = os.getenv("COMPANY_NAME", "SYNONYME PRIVE")
app.config["COMPANY_TAGLINE"] = os.getenv("COMPANY_TAGLINE", "Centre de Formation des Langues et de la Communication")
app.config["COMPANY_ADDRESS"] = os.getenv("COMPANY_ADDRESS", "Immeuble Al Ahram, Avenue Hassan II, Settat, Maroc")
app.config["COMPANY_PHONE"] = os.getenv("COMPANY_PHONE", "0600279850")
app.config["LOGO_PATH"] = os.path.join(BASE_DIR, "static", "logo-mark.png")
app.config["BACKUP_DIR"] = os.path.join(INSTANCE_DIR, "backups")
os.makedirs(app.config["BACKUP_DIR"], exist_ok=True)

db = SQLAlchemy(app)

WEEKDAY_LABELS = [
    "Lundi",
    "Mardi",
    "Mercredi",
    "Jeudi",
    "Vendredi",
    "Samedi",
    "Dimanche",
]
WEEKDAY_OPTIONS = list(enumerate(WEEKDAY_LABELS))
GROUP_SLOT_COUNT = 5


class FlexibleDate(TypeDecorator):
    impl = Date
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value).date()
        raise TypeError(f"Unsupported date value: {value!r}")

    def process_result_value(self, value, dialect):
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value).date()
        return value

DEFAULT_COLOR_PALETTE = [
    "#2563eb",
    "#7c3aed",
    "#db2777",
    "#ea580c",
    "#0891b2",
    "#16a34a",
    "#ca8a04",
    "#dc2626",
]


def weekday_label(index: int) -> str:
    return WEEKDAY_LABELS[index % 7]


def schedule_weekday(schedule) -> int:
    return schedule.lesson_date.weekday()


def next_schedule_occurrence(schedule, from_date: date | None = None) -> date:
    anchor = schedule.lesson_date
    base = max(anchor, from_date or date.today())
    delta = (schedule_weekday(schedule) - base.weekday()) % 7
    candidate = base + timedelta(days=delta)
    if candidate < anchor:
        candidate += timedelta(days=7)
    return candidate


def schedule_occurs_on(schedule, target_date: date) -> bool:
    if schedule.status == "cancelled":
        return False
    return target_date >= schedule.lesson_date and schedule_weekday(schedule) == target_date.weekday()


def schedule_display_day(schedule) -> str:
    return f"{weekday_label(schedule_weekday(schedule))} (chaque semaine, depuis le {schedule.lesson_date.strftime('%d/%m/%Y')})"


def normalize_hex_color(value: str | None, fallback: str = "#2563eb") -> str:
    raw = (value or "").strip()
    if not raw:
        return fallback
    if not raw.startswith("#"):
        raw = f"#{raw}"
    if re.fullmatch(r"#[0-9a-fA-F]{6}", raw):
        return raw.lower()
    return fallback


def default_color_for_index(index: int) -> str:
    if not index:
        return DEFAULT_COLOR_PALETTE[0]
    return DEFAULT_COLOR_PALETTE[(index - 1) % len(DEFAULT_COLOR_PALETTE)]


def text_color_for_background(hex_color: str) -> str:
    cleaned = normalize_hex_color(hex_color).lstrip("#")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    luminance = (0.299 * r) + (0.587 * g) + (0.114 * b)
    return "#0f172a" if luminance > 160 else "#ffffff"


def color_badge_style(hex_color: str) -> str:
    bg = normalize_hex_color(hex_color)
    fg = text_color_for_background(bg)
    return f"background:{bg};color:{fg};border-color:{bg};"


def schedules_for_date(query, target_date: date):
    items = query.all() if hasattr(query, "all") else list(query)
    filtered = [item for item in items if schedule_occurs_on(item, target_date)]
    return sorted(filtered, key=lambda item: (item.start_time, item.end_time, item.id))



def database_file_path() -> str:
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if uri.startswith("sqlite:///"):
        return uri.replace("sqlite:///", "", 1)
    return os.path.join(INSTANCE_DIR, "language_center.sqlite3")


def list_backups() -> list[dict]:
    items = []
    backup_dir = app.config["BACKUP_DIR"]
    for name in sorted(os.listdir(backup_dir), reverse=True):
        path = os.path.join(backup_dir, name)
        if not os.path.isfile(path):
            continue
        stat = os.stat(path)
        items.append({
            "name": name,
            "path": path,
            "size": stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime),
        })
    return items


def backup_file_label() -> str:
    return f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sqlite3"


def create_database_backup() -> str:
    source = database_file_path()
    if not os.path.exists(source):
        raise FileNotFoundError("Base de donnees introuvable.")
    destination = os.path.join(app.config["BACKUP_DIR"], backup_file_label())
    db.session.commit()
    db.session.remove()
    db.engine.dispose()
    shutil.copy2(source, destination)
    return destination


def restore_database_backup(backup_name: str) -> str:
    backup_path = os.path.join(app.config["BACKUP_DIR"], backup_name)
    if not os.path.isfile(backup_path):
        raise FileNotFoundError("Sauvegarde introuvable.")
    destination = database_file_path()
    db.session.commit()
    db.session.remove()
    db.engine.dispose()
    shutil.copy2(backup_path, destination)
    return destination


def format_file_size(size: int) -> str:
    value = float(size)
    units = ["octets", "Ko", "Mo", "Go"]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "octets":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} octets"

role_permissions = db.Table(
    "role_permissions",
    db.Column("role_id", db.Integer, db.ForeignKey("roles.id"), primary_key=True),
    db.Column("permission_id", db.Integer, db.ForeignKey("permissions.id"), primary_key=True),
)


class Role(db.Model):
    __tablename__ = "roles"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(40), unique=True, nullable=False)
    label = db.Column(db.String(80), nullable=False)
    description = db.Column(db.Text, default="")
    users = db.relationship("User", back_populates="role")
    permissions = db.relationship("Permission", secondary=role_permissions, back_populates="roles")


class Permission(db.Model):
    __tablename__ = "permissions"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(80), unique=True, nullable=False)
    label = db.Column(db.String(120), nullable=False)
    roles = db.relationship("Role", secondary=role_permissions, back_populates="permissions")


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    username = db.Column(db.String(60), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    phone = db.Column(db.String(40), default="")
    password_hash = db.Column(db.String(255), nullable=False)
    role_id = db.Column(db.Integer, db.ForeignKey("roles.id"), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id"), nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login_at = db.Column(db.DateTime, nullable=True)

    role = db.relationship("Role", back_populates="users")
    teacher_profile = db.relationship("Teacher", back_populates="linked_users", foreign_keys=[teacher_id])

    def has_permission(self, code: str) -> bool:
        if not self.is_active or not self.role:
            return False
        return any(permission.code == code for permission in self.role.permissions)

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class Subject(db.Model):
    __tablename__ = "subjects"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.Text, default="")
    status = db.Column(db.String(30), default="active")

    levels = db.relationship("Level", back_populates="subject")
    groups = db.relationship("Group", back_populates="subject")


class Level(db.Model):
    __tablename__ = "levels"

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subjects.id"), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    description = db.Column(db.Text, default="")
    order_no = db.Column(db.Integer, default=1)
    status = db.Column(db.String(30), default="active")

    subject = db.relationship("Subject", back_populates="levels")
    groups = db.relationship("Group", back_populates="level")


class Teacher(db.Model):
    __tablename__ = "teachers"

    id = db.Column(db.Integer, primary_key=True)
    teacher_code = db.Column(db.String(30), unique=True, nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(40), default="")
    email = db.Column(db.String(120), default="")
    address = db.Column(db.String(255), default="")
    specialization = db.Column(db.String(120), default="")
    salary_type = db.Column(db.String(30), default="monthly")
    salary_value = db.Column(db.Numeric(10, 2), default=0)
    availability_note = db.Column(db.Text, default="")
    color = db.Column(db.String(20), default="")
    status = db.Column(db.String(30), default="active")

    groups = db.relationship("Group", back_populates="teacher")
    schedules = db.relationship("Schedule", back_populates="teacher")
    linked_users = db.relationship("User", back_populates="teacher_profile", foreign_keys=[User.teacher_id])


class Classroom(db.Model):
    __tablename__ = "classrooms"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(40), unique=True, nullable=False)
    capacity = db.Column(db.Integer, default=20)
    location = db.Column(db.String(120), default="")
    note = db.Column(db.Text, default="")
    status = db.Column(db.String(30), default="active")

    groups = db.relationship("Group", back_populates="classroom")
    schedules = db.relationship("Schedule", back_populates="classroom")


class Group(db.Model):
    __tablename__ = "groups"

    id = db.Column(db.Integer, primary_key=True)
    group_code = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey("subjects.id"), nullable=False)
    level_id = db.Column(db.Integer, db.ForeignKey("levels.id"), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id"), nullable=False)
    classroom_id = db.Column(db.Integer, db.ForeignKey("classrooms.id"), nullable=False)
    max_students = db.Column(db.Integer, default=20)
    course_price = db.Column(db.Numeric(10, 2), default=0)
    start_date = db.Column(FlexibleDate(), nullable=True)
    end_date = db.Column(FlexibleDate(), nullable=True)
    status = db.Column(db.String(30), default="active")
    note = db.Column(db.Text, default="")
    color = db.Column(db.String(20), default="")

    subject = db.relationship("Subject", back_populates="groups")
    level = db.relationship("Level", back_populates="groups")
    teacher = db.relationship("Teacher", back_populates="groups")
    classroom = db.relationship("Classroom", back_populates="groups")
    enrollments = db.relationship("Enrollment", back_populates="group")
    schedules = db.relationship("Schedule", back_populates="group")

    @property
    def active_enrollments(self):
        items = [
            enrollment
            for enrollment in self.enrollments
            if enrollment.status != "archived"
            and enrollment.student
            and enrollment.student.status != "archived"
        ]
        return sorted(items, key=lambda enrollment: ((enrollment.student.full_name or "").lower(), enrollment.id))

    @property
    def students_count(self) -> int:
        return len(self.active_enrollments)

    @property
    def display_color(self) -> str:
        if self.color:
            return self.color
        if self.teacher and self.teacher.color:
            return self.teacher.color
        return default_color_for_index(self.id or 0)

    @property
    def schedule_slots(self):
        return self.upcoming_schedules

    @property
    def upcoming_schedules(self):
        items = [schedule for schedule in self.schedules if schedule.status != "cancelled"]
        return sorted(items, key=lambda schedule: (next_schedule_occurrence(schedule), schedule.start_time, schedule.id))

    @property
    def next_schedule(self):
        today_value = date.today()
        now_value = datetime.now().time()
        future_items = []
        for schedule in self.upcoming_schedules:
            occurrence = next_schedule_occurrence(schedule, today_value)
            if occurrence > today_value or (occurrence == today_value and schedule.end_time >= now_value):
                future_items.append(schedule)
        return future_items[0] if future_items else (self.upcoming_schedules[0] if self.upcoming_schedules else None)


class Student(db.Model):
    __tablename__ = "students"

    id = db.Column(db.Integer, primary_key=True)
    student_code = db.Column(db.String(30), unique=True, nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(40), default="")
    parent_phone = db.Column(db.String(40), default="")
    email = db.Column(db.String(120), default="")
    address = db.Column(db.String(255), default="")
    registration_date = db.Column(FlexibleDate(), default=date.today)
    status = db.Column(db.String(30), default="active")
    note = db.Column(db.Text, default="")

    enrollments = db.relationship("Enrollment", back_populates="student")
    attendances = db.relationship("Attendance", back_populates="student")
    payments = db.relationship("Payment", back_populates="student")
    receipts = db.relationship("Receipt", back_populates="student")
    certificates = db.relationship("Certificate", back_populates="student")

    @property
    def active_enrollments(self):
        items = [enrollment for enrollment in self.enrollments if enrollment.status != "archived"]
        return sorted(items, key=lambda enrollment: (((enrollment.group.name if enrollment.group else "") or "").lower(), enrollment.id))

    @property
    def current_group_names(self) -> str:
        names = [enrollment.group.name for enrollment in self.active_enrollments if enrollment.group]
        return ", ".join(names) if names else "-"

    @property
    def total_paid(self) -> Decimal:
        return sum((payment.amount or Decimal("0")) for payment in self.payments) or Decimal("0")

    @property
    def last_payment_date(self):
        if not self.payments:
            return None
        ordered = sorted(self.payments, key=lambda payment: (payment.payment_date or date.min, payment.id), reverse=True)
        return ordered[0].payment_date


    @property
    def next_payment_date(self):
        dates = [enrollment_next_payment_date(enrollment) for enrollment in self.active_enrollments]
        dates = [item for item in dates if item]
        return min(dates) if dates else None


class Enrollment(db.Model):
    __tablename__ = "enrollments"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    enrollment_date = db.Column(FlexibleDate(), default=date.today)
    price = db.Column(db.Numeric(10, 2), default=0)
    discount = db.Column(db.Numeric(10, 2), default=0)
    final_price = db.Column(db.Numeric(10, 2), default=0)
    payment_status = db.Column(db.String(30), default="unpaid")
    status = db.Column(db.String(30), default="active")
    note = db.Column(db.Text, default="")

    student = db.relationship("Student", back_populates="enrollments")
    group = db.relationship("Group", back_populates="enrollments")
    payments = db.relationship("Payment", back_populates="enrollment")

    @property
    def enrollment_no(self) -> str:
        year = (self.enrollment_date or date.today()).year
        sequence = self.id or 0
        return f"INS-{year}-{sequence:04d}"

    @property
    def amount_paid(self) -> Decimal:
        return sum((payment.amount or Decimal("0")) for payment in self.payments) or Decimal("0")

    @property
    def remaining_balance(self) -> Decimal:
        return (self.final_price or Decimal("0")) - self.amount_paid

    @property
    def monthly_amount(self) -> Decimal:
        if self.group and self.group.course_price and Decimal(self.group.course_price) > 0:
            return Decimal(self.group.course_price)
        if self.final_price and Decimal(self.final_price) > 0:
            return Decimal(self.final_price)
        return Decimal("0")

    @property
    def next_payment_date(self):
        return enrollment_next_payment_date(self)

    @property
    def payment_urgency_level(self):
        return payment_urgency_level(self.next_payment_date)

    @property
    def payment_urgency_label(self):
        return payment_urgency_label(self.next_payment_date)


class Schedule(db.Model):
    __tablename__ = "schedules"

    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id"), nullable=False)
    classroom_id = db.Column(db.Integer, db.ForeignKey("classrooms.id"), nullable=False)
    lesson_date = db.Column(FlexibleDate(), nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    status = db.Column(db.String(30), default="planned")

    group = db.relationship("Group", back_populates="schedules")
    teacher = db.relationship("Teacher", back_populates="schedules")
    classroom = db.relationship("Classroom", back_populates="schedules")
    attendances = db.relationship("Attendance", back_populates="schedule")


class Attendance(db.Model):
    __tablename__ = "attendance"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    schedule_id = db.Column(db.Integer, db.ForeignKey("schedules.id"), nullable=True)
    attendance_date = db.Column(FlexibleDate(), default=date.today)
    status = db.Column(db.String(30), default="present")
    justification = db.Column(db.Text, default="")
    observation = db.Column(db.Text, default="")
    marked_by = db.Column(db.String(120), default="")

    student = db.relationship("Student", back_populates="attendances")
    schedule = db.relationship("Schedule", back_populates="attendances")
    group = db.relationship("Group")


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("enrollments.id"), nullable=True)
    amount = db.Column(db.Numeric(10, 2), default=0)
    payment_date = db.Column(FlexibleDate(), default=date.today)
    payment_month = db.Column(db.Integer, nullable=False, default=lambda: date.today().month)
    payment_year = db.Column(db.Integer, nullable=False, default=lambda: date.today().year)
    payment_type = db.Column(db.String(30), default="cash")
    reference_no = db.Column(db.String(80), default="")
    note = db.Column(db.Text, default="")
    received_by = db.Column(db.String(120), default="")

    student = db.relationship("Student", back_populates="payments")
    group = db.relationship("Group")
    enrollment = db.relationship("Enrollment", back_populates="payments")
    receipt = db.relationship("Receipt", back_populates="payment", uselist=False)

    @property
    def payment_period_label(self) -> str:
        return f"{self.payment_month:02d}/{self.payment_year}" if self.payment_month and self.payment_year else "-"


class Receipt(db.Model):
    __tablename__ = "receipts"

    id = db.Column(db.Integer, primary_key=True)
    receipt_no = db.Column(db.String(40), unique=True, nullable=False)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False)
    issue_date = db.Column(FlexibleDate(), default=date.today)
    total_amount = db.Column(db.Numeric(10, 2), default=0)
    created_by = db.Column(db.String(120), default="")

    payment = db.relationship("Payment", back_populates="receipt")
    student = db.relationship("Student", back_populates="receipts")


class Certificate(db.Model):
    __tablename__ = "certificates"

    id = db.Column(db.Integer, primary_key=True)
    certificate_no = db.Column(db.String(40), unique=True, nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    certificate_type = db.Column(db.String(60), default="attestation_inscription")
    issue_date = db.Column(FlexibleDate(), default=date.today)
    content = db.Column(db.Text, default="")
    created_by = db.Column(db.String(120), default="")

    student = db.relationship("Student", back_populates="certificates")
    group = db.relationship("Group")


class ActivityLog(db.Model):
    __tablename__ = "activity_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_name = db.Column(db.String(120), default="")
    action = db.Column(db.String(60), nullable=False)
    entity_type = db.Column(db.String(60), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    description = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class NotificationLog(db.Model):
    __tablename__ = "notification_logs"

    id = db.Column(db.Integer, primary_key=True)
    channel = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(30), default="preview")
    provider = db.Column(db.String(60), default="")
    recipient_name = db.Column(db.String(120), default="")
    recipient_phone = db.Column(db.String(40), default="")
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("enrollments.id"), nullable=True)
    attendance_id = db.Column(db.Integer, db.ForeignKey("attendance.id"), nullable=True)
    context_type = db.Column(db.String(40), default="manual")
    message = db.Column(db.Text, default="")
    external_id = db.Column(db.String(120), default="")
    created_by = db.Column(db.String(120), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship("Student")
    enrollment = db.relationship("Enrollment")
    attendance = db.relationship("Attendance")


PERMISSION_DEFINITIONS = [
    ("dashboard.view", "Voir le tableau de bord"),
    ("students.view", "Voir les etudiants"),
    ("students.manage", "Gerer les etudiants"),
    ("teachers.view", "Voir les professeurs"),
    ("teachers.manage", "Gerer les professeurs"),
    ("subjects.manage", "Gerer les matieres"),
    ("levels.manage", "Gerer les niveaux"),
    ("classrooms.manage", "Gerer les salles"),
    ("groups.view", "Voir les groupes"),
    ("groups.manage", "Gerer les groupes"),
    ("schedules.view", "Voir l emploi du temps"),
    ("schedules.manage", "Gerer l emploi du temps"),
    ("attendance.view", "Voir les absences et presences"),
    ("attendance.manage", "Gerer les absences et presences"),
    ("payments.view", "Voir les paiements"),
    ("payments.manage", "Gerer les paiements"),
    ("receipts.print", "Imprimer les recus"),
    ("certificates.manage", "Gerer les attestations"),
    ("notifications.view", "Voir les rappels WhatsApp et SMS"),
    ("notifications.manage", "Envoyer des rappels WhatsApp et SMS"),
    ("users.manage", "Gerer les utilisateurs"),
    ("roles.view", "Voir les roles et permissions"),
    ("reports.view", "Voir les rapports"),
    ("backups.manage", "Gerer les sauvegardes de la base"),
    ("activity.view", "Voir l historique des actions"),
]

ROLE_PERMISSIONS = {
    "director": [code for code, _label in PERMISSION_DEFINITIONS],
    "secretary": [
        "dashboard.view",
        "students.view",
        "students.manage",
        "teachers.view",
        "teachers.manage",
        "subjects.manage",
        "levels.manage",
        "classrooms.manage",
        "groups.view",
        "groups.manage",
        "schedules.view",
        "schedules.manage",
        "attendance.view",
        "attendance.manage",
        "payments.view",
        "payments.manage",
        "receipts.print",
        "certificates.manage",
        "notifications.view",
        "notifications.manage",
        "reports.view",
        "backups.manage",
        "activity.view",
    ],
    "teacher": [
        "dashboard.view",
        "students.view",
        "students.manage",
        "teachers.view",
        "groups.view",
        "schedules.view",
        "attendance.view",
        "attendance.manage",
        "payments.view",
        "payments.manage",
        "receipts.print",
        "notifications.view",
        "notifications.manage",
        "reports.view",
    ],
}


@app.before_request
def load_current_user() -> None:
    user_id = session.get("user_id")
    g.user = db.session.get(User, user_id) if user_id else None


@app.context_processor
def inject_helpers():
    return {
        "current_user": g.get("user"),
        "can": lambda code: bool(g.get("user") and g.user.has_permission(code)),
        "today": date.today(),
        "current_month": date.today().month,
        "current_year": date.today().year,
        "weekday_label": weekday_label,
        "next_schedule_occurrence": next_schedule_occurrence,
        "schedule_display_day": schedule_display_day,
        "file_size": format_file_size,
        "activity_action_label": activity_action_label,
        "color_badge_style": color_badge_style,
        "attendance_counts_for_enrollment": attendance_counts_for_enrollment,
        "normalize_hex_color": normalize_hex_color,
        "branding": {
            "app_name": app.config["APP_NAME"],
            "company_name": app.config["COMPANY_NAME"],
            "tagline": app.config["COMPANY_TAGLINE"],
            "address": app.config["COMPANY_ADDRESS"],
            "phone": app.config["COMPANY_PHONE"],
        },
    }


@app.template_filter("money")
def money_filter(value) -> str:
    value = value or 0
    return f"{float(value):.2f}"


def current_user() -> User | None:
    return g.get("user")


def login_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))
        return view_func(*args, **kwargs)

    return wrapped_view


def permission_required(code: str):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(*args, **kwargs):
            user = current_user()
            if not user:
                return redirect(url_for("login"))
            if not user.has_permission(code):
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped_view

    return decorator


def parse_date(value: str | None, fallback: date | None = None) -> date | None:
    if not value:
        return fallback
    return datetime.strptime(value, "%Y-%m-%d").date()


def parse_time(value: str | None, fallback: time | None = None) -> time | None:
    if not value:
        return fallback
    return datetime.strptime(value, "%H:%M").time()


def next_date_for_weekday(weekday_index: int, reference_date: date | None = None) -> date:
    reference_date = reference_date or date.today()
    days_ahead = (weekday_index - reference_date.weekday()) % 7
    return reference_date + timedelta(days=days_ahead)


def decimal_value(value: str | None, fallback: Decimal = Decimal("0")) -> Decimal:
    if value in (None, ""):
        return fallback
    return Decimal(value)


def active_duplicate_enrollment(student_id: int, group_id: int, ignore_id: int | None = None):
    query = Enrollment.query.filter_by(student_id=student_id, group_id=group_id)
    if ignore_id:
        query = query.filter(Enrollment.id != ignore_id)
    for item in query.order_by(Enrollment.id.desc()).all():
        if item.status != "archived":
            return item
    return None


def attendance_counts_for_enrollment(enrollment):
    if not enrollment:
        return {"present": 0, "absent": 0, "late": 0, "excused": 0, "total": 0}
    counts = {"present": 0, "absent": 0, "late": 0, "excused": 0, "total": 0}
    items = Attendance.query.filter_by(student_id=enrollment.student_id, group_id=enrollment.group_id).all()
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1
        counts["total"] += 1
    return counts


def archive_student_related_enrollments(student):
    marker = "[AUTO-STUDENT-ARCHIVE]"
    for enrollment in student.enrollments:
        if enrollment.status == "archived":
            continue
        enrollment.status = "archived"
        enrollment.note = f"{marker} {enrollment.note or ''}".strip()


def restore_student_auto_archived_enrollments(student):
    marker = "[AUTO-STUDENT-ARCHIVE]"
    for enrollment in student.enrollments:
        note = enrollment.note or ""
        if enrollment.status == "archived" and marker in note:
            enrollment.status = "active"
            enrollment.note = note.replace(marker, "").strip()
            refresh_enrollment_status(enrollment)


def delete_enrollment_permanently(enrollment):
    for payment in Payment.query.filter_by(enrollment_id=enrollment.id).all():
        payment.enrollment_id = None
    for log in NotificationLog.query.filter_by(enrollment_id=enrollment.id).all():
        log.enrollment_id = None
    db.session.flush()
    db.session.delete(enrollment)


def delete_student_permanently(student):
    for log in NotificationLog.query.filter_by(student_id=student.id).all():
        db.session.delete(log)
    for item in list(student.receipts):
        db.session.delete(item)
    for item in list(student.certificates):
        db.session.delete(item)
    for item in list(student.attendances):
        db.session.delete(item)
    for item in list(student.payments):
        db.session.delete(item)
    for item in list(student.enrollments):
        db.session.delete(item)
    db.session.flush()
    db.session.delete(student)


def generate_code(prefix: str, model, field_name: str) -> str:
    latest = model.query.order_by(model.id.desc()).first()
    next_number = 1 if latest is None else latest.id + 1
    return f"{prefix}-{next_number:04d}"


def generate_daily_sequence(prefix: str) -> str:
    today_str = date.today().strftime("%Y%m%d")
    existing = (
        Receipt.query.filter(Receipt.receipt_no.like(f"{prefix}-{today_str}-%")).count()
        if prefix == "RCT"
        else Certificate.query.filter(Certificate.certificate_no.like(f"{prefix}-{today_str}-%")).count()
    )
    return f"{prefix}-{today_str}-{existing + 1:03d}"


def refresh_enrollment_status(enrollment: Enrollment | None) -> None:
    if not enrollment:
        return
    amount_paid = enrollment.amount_paid
    final_price = enrollment.final_price or Decimal("0")
    if amount_paid <= 0:
        enrollment.payment_status = "unpaid"
    elif amount_paid < final_price:
        enrollment.payment_status = "partial"
    else:
        enrollment.payment_status = "paid"


def schedule_conflict(lesson_date: date, start_time: time, end_time: time, teacher_id: int, classroom_id: int, ignore_id: int | None = None) -> str | None:
    weekday_index = lesson_date.weekday()
    schedules = Schedule.query.all()
    for schedule in schedules:
        if ignore_id and schedule.id == ignore_id:
            continue
        if schedule.status == "cancelled" or schedule_weekday(schedule) != weekday_index:
            continue
        overlaps = start_time < schedule.end_time and end_time > schedule.start_time
        if not overlaps:
            continue
        time_slot = f"{schedule.start_time.strftime('%H:%M')} - {schedule.end_time.strftime('%H:%M')}"
        group_label = schedule.group.name if schedule.group else "un autre groupe"
        teacher_label = schedule.teacher.full_name if schedule.teacher else "ce professeur"
        room_label = schedule.classroom.name if schedule.classroom else "cette salle"
        day_label = weekday_label(weekday_index)
        if schedule.teacher_id == teacher_id:
            return f"Conflit professeur : {teacher_label} a deja {group_label} chaque {day_label} de {time_slot}."
        if schedule.classroom_id == classroom_id:
            return f"Conflit salle : {room_label} est deja reservee pour {group_label} chaque {day_label} de {time_slot}."
    return None


def schedule_slot_prefixes(count: int = GROUP_SLOT_COUNT) -> list[str]:
    return [f"slot{index}" for index in range(1, count + 1)]


def extract_schedule_form_slot(prefix: str, teacher_id: int, classroom_id: int):
    weekday_value = (request.form.get(f"{prefix}_weekday_index") or "").strip()
    start_value = parse_time(request.form.get(f"{prefix}_start_time"))
    end_value = parse_time(request.form.get(f"{prefix}_end_time"))
    teacher_value = int(request.form.get(f"{prefix}_teacher_id") or teacher_id)
    classroom_value = int(request.form.get(f"{prefix}_classroom_id") or classroom_id)
    if not weekday_value and not start_value and not end_value:
        return None
    if not weekday_value or not start_value or not end_value:
        raise ValueError("Complète le jour, l heure de début et l heure de fin pour chaque créneau du groupe.")
    if end_value <= start_value:
        raise ValueError("L heure de fin doit être après l heure de début.")
    return {
        "lesson_date": next_date_for_weekday(int(weekday_value)),
        "start_time": start_value,
        "end_time": end_value,
        "teacher_id": teacher_value,
        "classroom_id": classroom_value,
    }


def save_group_schedule_slots(group: Group, slots: list[dict]):
    existing = sorted(group.schedules, key=lambda item: (item.id or 0))
    active_existing = [item for item in existing if item.status != "cancelled"]
    ignore_ids = [item.id for item in active_existing[:len(slots)] if item.id]
    for index, slot in enumerate(slots):
        ignore_id = ignore_ids[index] if index < len(ignore_ids) else None
        conflict = schedule_conflict(
            slot["lesson_date"], slot["start_time"], slot["end_time"], slot["teacher_id"], slot["classroom_id"], ignore_id=ignore_id
        )
        if conflict:
            raise ValueError(conflict)

    for index, slot in enumerate(slots):
        if index < len(active_existing):
            schedule = active_existing[index]
            schedule.group_id = group.id
            schedule.teacher_id = slot["teacher_id"]
            schedule.classroom_id = slot["classroom_id"]
            schedule.lesson_date = slot["lesson_date"]
            schedule.start_time = slot["start_time"]
            schedule.end_time = slot["end_time"]
            schedule.status = "planned"
        else:
            db.session.add(Schedule(
                group_id=group.id,
                teacher_id=slot["teacher_id"],
                classroom_id=slot["classroom_id"],
                lesson_date=slot["lesson_date"],
                start_time=slot["start_time"],
                end_time=slot["end_time"],
                status="planned",
            ))

    for extra in active_existing[len(slots):]:
        extra.status = "cancelled"


def teacher_group_ids(user: User) -> list[int]:
    if not user or user.role.name != "teacher" or not user.teacher_id:
        return []
    return [group.id for group in Group.query.filter_by(teacher_id=user.teacher_id).all()]


def student_access_or_404(student: Student) -> None:
    user = current_user()
    if user and user.role.name == "teacher":
        allowed_groups = set(teacher_group_ids(user))
        if not any(enrollment.group_id in allowed_groups for enrollment in student.enrollments):
            abort(403)


def group_access_or_404(group: Group) -> None:
    user = current_user()
    if user and user.role.name == "teacher" and group.teacher_id != user.teacher_id:
        abort(403)


def default_certificate_content(student: Student, group: Group, certificate_type: str) -> str:
    label = {
        "attestation_inscription": "attestation d'inscription",
        "attestation_suivi": "attestation de suivi",
        "attestation_fin": "attestation de fin de formation",
    }.get(certificate_type, certificate_type)
    return (
        f"Nous, administration de {app.config['COMPANY_NAME']}, attestons que {student.full_name} "
        f"est inscrit(e) au groupe {group.name} ({group.subject.name} - {group.level.name}). "
        f"Cette attestation est délivrée à la demande de l'intéressé(e) pour servir et valoir ce que de droit. "
        f"Type : {label}."
    )


def monthly_paid_amount(enrollment: Enrollment, month: int, year: int) -> Decimal:
    total = Decimal("0")
    for payment in enrollment.payments:
        pay_month = payment.payment_month or (payment.payment_date.month if payment.payment_date else None)
        pay_year = payment.payment_year or (payment.payment_date.year if payment.payment_date else None)
        if pay_month == month and pay_year == year:
            total += payment.amount or Decimal("0")
    return total


def enrollment_next_payment_date(enrollment: Enrollment | None):
    if not enrollment or enrollment.status == "archived":
        return None
    if enrollment.payments:
        ordered = sorted(
            enrollment.payments,
            key=lambda payment: (payment.payment_date or date.min, payment.id),
            reverse=True,
        )
        anchor = ordered[0].payment_date or enrollment.enrollment_date or date.today()
    else:
        anchor = enrollment.enrollment_date or date.today()
    return anchor + timedelta(days=28)


def payment_urgency_level(next_date):
    if not next_date:
        return "info"
    delta = (next_date - date.today()).days
    if delta < 0:
        return "danger"
    if delta <= 7:
        return "warning"
    return "success"


def payment_urgency_label(next_date):
    level = payment_urgency_level(next_date)
    return {
        "danger": "En retard",
        "warning": "Bientot a payer",
        "success": "A jour",
        "info": "A definir",
    }.get(level, "A definir")


def monthly_due_rows(month: int | None = None, year: int | None = None):
    today_ref = date.today()
    month = month or today_ref.month
    year = year or today_ref.year
    rows = []
    enrollments = Enrollment.query.order_by(Enrollment.enrollment_date.desc()).all()
    for enrollment in enrollments:
        if enrollment.status == "archived" or not enrollment.group or not enrollment.student:
            continue
        if enrollment.student.status == "archived" or enrollment.group.status == "archived":
            continue
        due = enrollment.monthly_amount
        paid = monthly_paid_amount(enrollment, month, year)
        remaining = due - paid
        last_payment = None
        matching = [p for p in enrollment.payments if (p.payment_month or (p.payment_date.month if p.payment_date else None)) == month and (p.payment_year or (p.payment_date.year if p.payment_date else None)) == year]
        matching.sort(key=lambda p: (p.payment_date or date.min, p.id), reverse=True)
        if matching:
            last_payment = matching[0].payment_date
        rows.append({
            "enrollment": enrollment,
            "student": enrollment.student,
            "group": enrollment.group,
            "due": due,
            "paid": paid,
            "remaining": remaining if remaining > 0 else Decimal("0"),
            "is_unpaid": paid <= 0,
            "is_partial": paid > 0 and paid < due,
            "last_payment_date": last_payment,
            "period_label": f"{month:02d}/{year}",
        })
    rows.sort(key=lambda item: (0 if item["is_unpaid"] else 1 if item["is_partial"] else 2, item["student"].full_name.lower()))
    return rows


def unpaid_enrollments(limit: int = 5):
    rows = monthly_due_rows()
    pending = [item["enrollment"] for item in rows if item["remaining"] > 0]
    return pending[:limit]


def filtered_status_query(query, model, status_filter: str = "active"):
    if not hasattr(model, "status"):
        return query
    if status_filter == "archived":
        return query.filter(model.status == "archived")
    if status_filter == "all":
        return query
    return query.filter(model.status != "archived")


def filtered_user_query(query, status_filter: str = "active"):
    if status_filter == "inactive":
        return query.filter(User.is_active.is_(False))
    if status_filter == "all":
        return query
    return query.filter(User.is_active.is_(True))


def log_activity(action: str, entity_type: str, entity_id: int | None, description: str) -> None:
    user = current_user()
    user_name = session.get("user_name") or session.get("username") or "Systeme"
    if user is not None:
        try:
            user_name = getattr(user, "full_name", None) or getattr(user, "username", None) or user_name
        except Exception:
            pass
    db.session.add(
        ActivityLog(
            user_name=user_name,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id or 0,
            description=description,
        )
    )


def activity_action_label(action: str) -> str:
    labels = {
        "create": "Création",
        "update": "Modification",
        "archive": "Archivage",
        "restore": "Restauration",
        "deactivate": "Désactivation",
        "activate": "Activation",
        "payment": "Paiement",
        "notification": "Notification",
        "login": "Connexion",
        "logout": "Déconnexion",
        "backup": "Sauvegarde",
        "restore_backup": "Restauration base",
        "delete_backup": "Suppression sauvegarde",
    }
    return labels.get(action, action.replace("_", " ").title())


def archive_entity(item, entity_type: str, description: str, archived_value: str = "archived") -> None:
    if getattr(item, "status", None) == archived_value:
        return
    setattr(item, "status", archived_value)
    log_activity("archive", entity_type, item.id, description)


def restore_entity(item, entity_type: str, description: str, restored_value: str = "active") -> None:
    setattr(item, "status", restored_value)
    log_activity("restore", entity_type, item.id, description)


def deactivate_user_item(user_item: User, description: str) -> None:
    user_item.is_active = False
    log_activity("deactivate", "users", user_item.id, description)


def activate_user_item(user_item: User, description: str) -> None:
    user_item.is_active = True
    log_activity("activate", "users", user_item.id, description)


def format_money(value) -> str:
    return f"{float(value or 0):.2f}"


def pdf_response(filename: str, draw_callback):
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    draw_callback(pdf)
    pdf.save()
    buffer.seek(0)
    return send_file(buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


def draw_wrapped_text(pdf, text: str, x: float, y: float, max_width: float, font_name: str = "Helvetica", font_size: int = 11, leading: int = 16):
    words = (text or "").split()
    if not words:
        return y
    line = ""
    pdf.setFont(font_name, font_size)
    for word in words:
        trial = f"{line} {word}".strip()
        if stringWidth(trial, font_name, font_size) <= max_width:
            line = trial
        else:
            pdf.drawString(x, y, line)
            y -= leading
            line = word
    if line:
        pdf.drawString(x, y, line)
        y -= leading
    return y


def pdf_header(pdf, title: str, subtitle: str | None = None):
    width, height = A4
    pdf.setTitle(title)
    logo_path = app.config.get("LOGO_PATH")
    if logo_path and os.path.exists(logo_path):
        try:
            pdf.drawImage(logo_path, 2 * cm, height - 4.3 * cm, width=3.3 * cm, height=3.3 * cm, preserveAspectRatio=True, mask='auto')
        except Exception:
            pass
    text_x = 5.7 * cm
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(text_x, height - 2.0 * cm, app.config["COMPANY_NAME"])
    pdf.setFont("Helvetica", 10)
    pdf.drawString(text_x, height - 2.7 * cm, app.config["COMPANY_TAGLINE"])
    pdf.drawString(text_x, height - 3.2 * cm, app.config["COMPANY_ADDRESS"])
    pdf.drawString(text_x, height - 3.7 * cm, f"Tél : {app.config['COMPANY_PHONE']}")
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawString(2 * cm, height - 5.0 * cm, title)
    pdf.setFont("Helvetica", 10)
    if subtitle:
        pdf.drawString(2 * cm, height - 5.7 * cm, subtitle)
    pdf.drawRightString(width - 2 * cm, height - 2 * cm, datetime.now().strftime("Généré le %d/%m/%Y %H:%M"))
    pdf.line(2 * cm, height - 6.1 * cm, width - 2 * cm, height - 6.1 * cm)
    return height - 7.0 * cm


def ensure_pdf_page(pdf, y: float, min_y: float = 2.5 * cm) -> float:
    width, height = A4
    if y >= min_y:
        return y
    pdf.showPage()
    return pdf_header(pdf, app.config["COMPANY_NAME"], "Suite du document")


def render_payment_receipt_pdf(payment: Payment):
    receipt = payment.receipt

    def draw(pdf):
        y = pdf_header(pdf, "Recu de paiement", f"Numero {receipt.receipt_no}")
        pdf.setFont("Helvetica", 12)
        lines = [
            f"Date : {receipt.issue_date.strftime('%d/%m/%Y')}",
            f"Etudiant : {payment.student.full_name}",
            f"Groupe : {payment.group.name}",
            f"Montant : {format_money(payment.amount)}",
            f"Type de paiement : {payment.payment_type}",
            f"Reference : {payment.reference_no or '-'}",
            f"Encaisse par : {payment.received_by}",
        ]
        for line in lines:
            pdf.drawString(2 * cm, y, line)
            y -= 0.8 * cm
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(2 * cm, y - 0.2 * cm, "Observation")
        y -= 1 * cm
        y = draw_wrapped_text(pdf, payment.note or "Aucune observation.", 2 * cm, y, 16 * cm)
        pdf.line(2 * cm, 4 * cm, 9 * cm, 4 * cm)
        pdf.line(12 * cm, 4 * cm, 19 * cm, 4 * cm)
        pdf.drawString(2 * cm, 3.4 * cm, "Signature administration")
        pdf.drawString(12 * cm, 3.4 * cm, "Signature etudiant")

    return pdf_response(f"recu_{receipt.receipt_no}.pdf", draw)


def render_certificate_pdf(certificate: Certificate):
    def draw(pdf):
        y = pdf_header(pdf, "Attestation", f"Numero {certificate.certificate_no}")
        pdf.setFont("Helvetica", 12)
        pdf.drawString(2 * cm, y, f"Type : {certificate.certificate_type}")
        y -= 0.8 * cm
        pdf.drawString(2 * cm, y, f"Date : {certificate.issue_date.strftime('%d/%m/%Y')}")
        y -= 1.2 * cm
        pdf.setFont("Helvetica-Bold", 13)
        pdf.drawString(2 * cm, y, f"Etudiant : {certificate.student.full_name}")
        y -= 0.9 * cm
        pdf.setFont("Helvetica", 12)
        pdf.drawString(2 * cm, y, f"Groupe : {certificate.group.name}")
        y -= 1.2 * cm
        y = draw_wrapped_text(pdf, certificate.content or "", 2 * cm, y, 16 * cm, font_size=12, leading=20)
        pdf.line(12 * cm, 4 * cm, 19 * cm, 4 * cm)
        pdf.drawString(12 * cm, 3.4 * cm, "Direction")

    return pdf_response(f"attestation_{certificate.certificate_no}.pdf", draw)


def render_today_report_pdf(selected_date: date, items: list[Schedule], occupied_rooms: list[str]):
    def draw(pdf):
        y = pdf_header(pdf, "Rapport du jour", selected_date.strftime("Date %d/%m/%Y"))
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(2 * cm, y, "Salles occupees")
        y -= 0.8 * cm
        pdf.setFont("Helvetica", 11)
        rooms = ", ".join(occupied_rooms) if occupied_rooms else "Aucune salle occupee."
        y = draw_wrapped_text(pdf, rooms, 2 * cm, y, 16 * cm)
        y -= 0.4 * cm
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(2 * cm, y, "Cours du jour")
        y -= 0.8 * cm
        pdf.setFont("Helvetica", 10)
        for item in items:
            y = ensure_pdf_page(pdf, y)
            line = f"{item.start_time.strftime('%H:%M')} - {item.end_time.strftime('%H:%M')} | {item.group.name} | {item.teacher.full_name} | {item.classroom.name}"
            y = draw_wrapped_text(pdf, line, 2 * cm, y, 16 * cm, font_size=10, leading=14)
        if not items:
            pdf.drawString(2 * cm, y, "Aucun cours.")

    return pdf_response(f"rapport_jour_{selected_date.isoformat()}.pdf", draw)




def render_group_students_pdf(group: Group):
    def draw(pdf):
        y = pdf_header(pdf, "Liste des eleves du groupe", f"{group.name} - {group.group_code}")
        pdf.setFont("Helvetica", 11)
        summary_lines = [
            f"Matiere : {group.subject.name}",
            f"Niveau : {group.level.name}",
            f"Professeur : {group.teacher.full_name}",
            f"Salle : {group.classroom.name}",
            f"Nombre d'eleves : {group.students_count}",
        ]
        for line in summary_lines:
            pdf.drawString(2 * cm, y, line)
            y -= 0.7 * cm
        y -= 0.2 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Eleve")
        pdf.drawString(8.5 * cm, y, "Telephone")
        pdf.drawString(12 * cm, y, "Paiement")
        pdf.drawString(15.5 * cm, y, "Reste")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 10)
        enrollments = group.active_enrollments
        if not enrollments:
            pdf.drawString(2 * cm, y, "Aucun eleve inscrit dans ce groupe.")
            return
        for enrollment in enrollments:
            y = ensure_pdf_page(pdf, y)
            student = enrollment.student
            pdf.drawString(2 * cm, y, (student.full_name or "")[:40])
            pdf.drawString(8.5 * cm, y, (student.phone or "-")[:18])
            pdf.drawRightString(14.8 * cm, y, format_money(enrollment.amount_paid))
            pdf.drawRightString(18.8 * cm, y, format_money(enrollment.remaining_balance))
            y -= 0.6 * cm

    filename = f"groupe_{group.group_code}_eleves.pdf"
    return pdf_response(filename, draw)


def render_group_attendance_pdf(group: Group, items: list[Attendance]):
    def draw(pdf):
        y = pdf_header(pdf, "Absences et presences du groupe", f"{group.name} - {group.group_code}")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(2 * cm, y, f"Professeur : {group.teacher.full_name}")
        y -= 0.7 * cm
        pdf.drawString(2 * cm, y, f"Periode du groupe : {group.start_date or '-'} au {group.end_date or '-'}")
        y -= 0.9 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Date")
        pdf.drawString(4.2 * cm, y, "Eleve")
        pdf.drawString(11.8 * cm, y, "Statut")
        pdf.drawString(14.6 * cm, y, "Justification")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 10)
        if not items:
            pdf.drawString(2 * cm, y, "Aucune absence ou presence enregistree pour ce groupe.")
            return
        for item in items:
            y = ensure_pdf_page(pdf, y)
            pdf.drawString(2 * cm, y, item.attendance_date.strftime('%d/%m/%Y'))
            pdf.drawString(4.2 * cm, y, (item.student.full_name or '')[:35])
            pdf.drawString(11.8 * cm, y, (item.status or '')[:10])
            pdf.drawString(14.6 * cm, y, (item.justification or '-')[:30])
            y -= 0.6 * cm

    filename = f"groupe_{group.group_code}_absences.pdf"
    return pdf_response(filename, draw)


def render_group_attendance_sheet_pdf(group: Group, selected_date: date):
    def draw(pdf):
        subtitle = f"{group.name} - {group.group_code} - {selected_date.strftime('%d/%m/%Y')}"
        y = pdf_header(pdf, "Feuille de presence", subtitle)
        pdf.setFont("Helvetica", 11)
        schedule = group.next_schedule
        schedule_line = "Horaire : -"
        if schedule:
            schedule_line = f"Horaire hebdomadaire : {weekday_label(schedule.lesson_date.weekday())} {schedule.start_time.strftime('%H:%M')} - {schedule.end_time.strftime('%H:%M')}"
        meta_lines = [
            f"Professeur : {group.teacher.full_name}",
            f"Salle : {group.classroom.name if group.classroom else '-'}",
            schedule_line,
            f"Date de la feuille : {selected_date.strftime('%d/%m/%Y')}",
        ]
        for line in meta_lines:
            pdf.drawString(2 * cm, y, line)
            y -= 0.65 * cm
        y -= 0.1 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "#")
        pdf.drawString(3 * cm, y, "Eleve")
        pdf.drawString(10.5 * cm, y, "Telephone")
        pdf.drawString(14.2 * cm, y, "P")
        pdf.drawString(15.3 * cm, y, "A")
        pdf.drawString(16.4 * cm, y, "R")
        pdf.drawString(17.5 * cm, y, "J")
        pdf.drawString(18.3 * cm, y, "Observation")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 10)
        enrollments = group.active_enrollments
        if not enrollments:
            pdf.drawString(2 * cm, y, "Aucun eleve inscrit dans ce groupe.")
            return
        for idx, enrollment in enumerate(enrollments, start=1):
            y = ensure_pdf_page(pdf, y)
            student = enrollment.student
            pdf.drawString(2 * cm, y, str(idx))
            pdf.drawString(3 * cm, y, (student.full_name or '')[:34])
            pdf.drawString(10.5 * cm, y, (student.phone or '-')[:16])
            box_y = y - 0.18 * cm
            for x in [14.2 * cm, 15.3 * cm, 16.4 * cm, 17.5 * cm]:
                pdf.rect(x, box_y, 0.45 * cm, 0.45 * cm)
            pdf.line(18.2 * cm, y - 0.05 * cm, 19 * cm, y - 0.05 * cm)
            y -= 0.68 * cm

    filename = f"groupe_{group.group_code}_presence_{selected_date.isoformat()}.pdf"
    return pdf_response(filename, draw)


def render_group_payments_pdf(group: Group, items: list[Payment]):
    def draw(pdf):
        y = pdf_header(pdf, "Paiements du groupe", f"{group.name} - {group.group_code}")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(2 * cm, y, f"Professeur : {group.teacher.full_name}")
        y -= 0.7 * cm
        pdf.drawString(2 * cm, y, f"Nombre de paiements : {len(items)}")
        y -= 0.9 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Date")
        pdf.drawString(4.2 * cm, y, "Eleve")
        pdf.drawString(11.8 * cm, y, "Type")
        pdf.drawString(14.2 * cm, y, "Montant")
        pdf.drawString(17 * cm, y, "Reference")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 10)
        if not items:
            pdf.drawString(2 * cm, y, "Aucun paiement enregistre pour ce groupe.")
            return
        for item in items:
            y = ensure_pdf_page(pdf, y)
            pdf.drawString(2 * cm, y, item.payment_date.strftime('%d/%m/%Y'))
            pdf.drawString(4.2 * cm, y, (item.student.full_name or '')[:35])
            pdf.drawString(11.8 * cm, y, (item.payment_type or '')[:10])
            pdf.drawRightString(16.4 * cm, y, format_money(item.amount))
            pdf.drawString(17 * cm, y, (item.reference_no or '-')[:18])
            y -= 0.6 * cm

    filename = f"groupe_{group.group_code}_paiements.pdf"
    return pdf_response(filename, draw)


def parse_range(default_days: int = 30):
    end_date = parse_date(request.args.get("end_date"), date.today()) or date.today()
    start_date = parse_date(request.args.get("start_date"), end_date - timedelta(days=default_days - 1)) or end_date - timedelta(days=default_days - 1)
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


def month_bounds(year: int, month: int):
    start_date = date(year, month, 1)
    if month == 12:
        end_date = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end_date = date(year, month + 1, 1) - timedelta(days=1)
    return start_date, end_date




def build_attendance_report(start_date: date, end_date: date, user: User, group_id: int | None = None, student_id: int | None = None, status_filter: str = "all"):
    query = Attendance.query.filter(Attendance.attendance_date >= start_date, Attendance.attendance_date <= end_date)

    if user.role.name == "teacher" and user.teacher_id:
        group_ids = teacher_group_ids(user)
        query = query.filter(Attendance.group_id.in_(group_ids))

    if group_id:
        query = query.filter(Attendance.group_id == group_id)
    if student_id:
        query = query.filter(Attendance.student_id == student_id)

    if status_filter == "all":
        query = query.filter(Attendance.status.in_(["absent", "late", "excused"]))
    else:
        query = query.filter(Attendance.status == status_filter)

    items = query.order_by(Attendance.attendance_date.desc(), Attendance.id.desc()).all()

    by_status = {"absent": 0, "late": 0, "excused": 0}
    by_group = defaultdict(int)
    by_student = defaultdict(int)
    for item in items:
        by_status[item.status] = by_status.get(item.status, 0) + 1
        by_group[item.group.name if item.group else "-"] += 1
        by_student[item.student.full_name if item.student else "-"] += 1

    return {
        "start_date": start_date,
        "end_date": end_date,
        "items": items,
        "total": len(items),
        "by_status": by_status,
        "by_group": dict(sorted(by_group.items(), key=lambda x: x[1], reverse=True)),
        "by_student": dict(sorted(by_student.items(), key=lambda x: x[1], reverse=True)),
        "group": db.session.get(Group, group_id) if group_id else None,
        "student": db.session.get(Student, student_id) if student_id else None,
        "status_filter": status_filter,
    }


def render_attendance_report_pdf(report: dict, filename: str):
    def draw(pdf):
        period = f"Periode du {report['start_date'].strftime('%d/%m/%Y')} au {report['end_date'].strftime('%d/%m/%Y')}"
        y = pdf_header(pdf, "Rapport des absences", period)
        pdf.setFont("Helvetica", 10)
        filters = []
        if report.get("group"):
            filters.append(f"Groupe : {report['group'].name}")
        if report.get("student"):
            filters.append(f"Etudiant : {report['student'].full_name}")
        status_label = {"all": "Tous les incidents", "absent": "Absents", "late": "Retards", "excused": "Justifies"}.get(report.get("status_filter"), report.get("status_filter"))
        filters.append(f"Filtre : {status_label}")
        for line in filters:
            pdf.drawString(2 * cm, y, line)
            y -= 0.5 * cm
        y -= 0.2 * cm
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(2 * cm, y, f"Total : {report['total']}")
        y -= 0.7 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Date")
        pdf.drawString(4 * cm, y, "Etudiant")
        pdf.drawString(9.5 * cm, y, "Groupe")
        pdf.drawString(14.5 * cm, y, "Statut")
        pdf.drawString(17.2 * cm, y, "Observation")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 9)
        for item in report['items']:
            y = ensure_pdf_page(pdf, y)
            pdf.drawString(2 * cm, y, item.attendance_date.strftime('%d/%m/%Y'))
            pdf.drawString(4 * cm, y, (item.student.full_name if item.student else '-')[:28])
            pdf.drawString(9.5 * cm, y, (item.group.name if item.group else '-')[:24])
            status_text = {"absent": "Absent", "late": "Retard", "excused": "Justifie", "present": "Present"}.get(item.status, item.status)
            pdf.drawString(14.5 * cm, y, status_text)
            pdf.drawString(17.2 * cm, y, (item.justification or item.observation or '-')[:18])
            y -= 0.5 * cm
        if not report['items']:
            pdf.drawString(2 * cm, y, "Aucune absence pour la selection en cours.")
    return pdf_response(filename, draw)

def build_cash_report(start_date: date, end_date: date, user: User, label: str):
    payments_query = Payment.query.filter(Payment.payment_date >= start_date, Payment.payment_date <= end_date)
    if user.role.name == "teacher" and user.teacher_id:
        group_ids = teacher_group_ids(user)
        payments_query = payments_query.filter(Payment.group_id.in_(group_ids))
    payments = payments_query.order_by(Payment.payment_date.asc(), Payment.id.asc()).all()

    total_amount = sum((payment.amount or Decimal("0")) for payment in payments) or Decimal("0")
    by_type = defaultdict(lambda: Decimal("0"))
    by_group = defaultdict(lambda: {"amount": Decimal("0"), "count": 0})
    for payment in payments:
        by_type[payment.payment_type or "cash"] += payment.amount or Decimal("0")
        group_name = payment.group.name if payment.group else "-"
        by_group[group_name]["amount"] += payment.amount or Decimal("0")
        by_group[group_name]["count"] += 1

    group_rows = [
        {"name": name, "amount": values["amount"], "count": values["count"]}
        for name, values in by_group.items()
    ]
    group_rows.sort(key=lambda row: (row["amount"], row["count"], row["name"]), reverse=True)

    return {
        "label": label,
        "start_date": start_date,
        "end_date": end_date,
        "payments": payments,
        "payments_count": len(payments),
        "total_amount": total_amount,
        "by_type": dict(by_type),
        "group_rows": group_rows,
    }


def render_cash_report_pdf(report: dict, filename: str, title: str):
    def draw(pdf):
        subtitle = f"Periode {report['start_date'].strftime('%d/%m/%Y')} - {report['end_date'].strftime('%d/%m/%Y')}"
        y = pdf_header(pdf, title, subtitle)
        pdf.setFont("Helvetica", 11)
        summary = [
            f"Paiements : {report['payments_count']}",
            f"Total encaisse : {format_money(report['total_amount'])}",
        ]
        for line in summary:
            pdf.drawString(2 * cm, y, line)
            y -= 0.6 * cm
        y -= 0.2 * cm
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(2 * cm, y, "Repartition par type")
        y -= 0.6 * cm
        pdf.setFont("Helvetica", 10)
        if report['by_type']:
            for key, value in report['by_type'].items():
                y = ensure_pdf_page(pdf, y)
                pdf.drawString(2 * cm, y, f"{key}")
                pdf.drawRightString(10 * cm, y, format_money(value))
                y -= 0.5 * cm
        else:
            pdf.drawString(2 * cm, y, "Aucun paiement sur la periode.")
            y -= 0.5 * cm
        y -= 0.2 * cm
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(2 * cm, y, "Details")
        y -= 0.7 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Date")
        pdf.drawString(4 * cm, y, "Eleve")
        pdf.drawString(10 * cm, y, "Groupe")
        pdf.drawString(14.8 * cm, y, "Type")
        pdf.drawRightString(19 * cm, y, "Montant")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 9)
        for payment in report['payments']:
            y = ensure_pdf_page(pdf, y)
            pdf.drawString(2 * cm, y, payment.payment_date.strftime('%d/%m/%Y'))
            pdf.drawString(4 * cm, y, (payment.student.full_name or '-')[:32])
            pdf.drawString(10 * cm, y, (payment.group.name if payment.group else '-')[:22])
            pdf.drawString(14.8 * cm, y, (payment.payment_type or '-')[:10])
            pdf.drawRightString(19 * cm, y, format_money(payment.amount))
            y -= 0.5 * cm
        if not report['payments']:
            pdf.drawString(2 * cm, y, "Aucun paiement enregistre.")

    return pdf_response(filename, draw)


def compute_statistics(start_date: date, end_date: date, user: User):
    payments_query = Payment.query.filter(Payment.payment_date >= start_date, Payment.payment_date <= end_date)
    attendance_query = Attendance.query.filter(Attendance.attendance_date >= start_date, Attendance.attendance_date <= end_date)
    schedules_query = Schedule.query
    groups_query = filtered_status_query(Group.query, Group, "active")
    students_query = filtered_status_query(Student.query, Student, "active")
    enrollments_list = [item for item in Enrollment.query.all() if item.status != "archived"]

    if user.role.name == "teacher" and user.teacher_id:
        group_ids = teacher_group_ids(user)
        payments_query = payments_query.filter(Payment.group_id.in_(group_ids))
        attendance_query = attendance_query.filter(Attendance.group_id.in_(group_ids))
        schedules_query = schedules_query.filter(Schedule.group_id.in_(group_ids))
        groups_query = groups_query.filter(Group.id.in_(group_ids))
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id.in_(group_ids)).distinct()
        enrollments_list = [item for item in enrollments_list if item.group_id in group_ids]

    payments = payments_query.order_by(Payment.payment_date.asc()).all()
    attendance_items = attendance_query.order_by(Attendance.attendance_date.asc()).all()
    schedules_items = schedules_query.order_by(Schedule.lesson_date.asc()).all()
    groups = groups_query.order_by(Group.name.asc()).all()

    revenue_total = sum((item.amount or Decimal("0")) for item in payments) or Decimal("0")
    average_payment = revenue_total / len(payments) if payments else Decimal("0")
    payment_types = defaultdict(lambda: Decimal("0"))
    for item in payments:
        payment_types[item.payment_type] += item.amount or Decimal("0")

    attendance_breakdown = {"present": 0, "absent": 0, "late": 0, "excused": 0}
    for item in attendance_items:
        attendance_breakdown[item.status] = attendance_breakdown.get(item.status, 0) + 1
    attendance_total = sum(attendance_breakdown.values())
    attendance_rate = (attendance_breakdown.get("present", 0) * Decimal("100") / Decimal(attendance_total or 1)) if attendance_total else Decimal("0")

    pending_balance = sum((item.remaining_balance for item in enrollments_list if item.remaining_balance > 0), Decimal("0"))

    top_groups = []
    for group in groups:
        group_enrollments = [item for item in enrollments_list if item.group_id == group.id]
        group_payments = [payment for payment in payments if payment.group_id == group.id]
        if not group_enrollments and not group_payments:
            continue
        top_groups.append({
            "id": group.id,
            "name": group.name,
            "code": group.group_code,
            "teacher_name": group.teacher.full_name if group.teacher else "-",
            "teacher_id": group.teacher.id if group.teacher else None,
            "level_name": group.level.name if group.level else "-",
            "subject_name": group.subject.name if group.subject else "-",
            "students": len(group_enrollments),
            "fill_rate": round((len(group_enrollments) * 100 / (group.max_students or 1)), 1) if group.max_students else 0,
            "revenue": sum((payment.amount or Decimal("0")) for payment in group_payments) or Decimal("0"),
            "remaining": sum((item.remaining_balance for item in group_enrollments if item.remaining_balance > 0), Decimal("0")),
            "display_color": group.display_color,
        })
    top_groups.sort(key=lambda item: (item["revenue"], item["students"]), reverse=True)

    teacher_scope = filtered_status_query(Teacher.query, Teacher, "active")
    if user.role.name == "teacher" and user.teacher_id:
        teacher_scope = teacher_scope.filter(Teacher.id == user.teacher_id)
    top_teachers = []
    for teacher in teacher_scope.order_by(Teacher.full_name.asc()).all():
        teacher_groups = [group for group in groups if group.teacher_id == teacher.id]
        if not teacher_groups:
            continue
        teacher_group_ids = {group.id for group in teacher_groups}
        teacher_students = [item for item in enrollments_list if item.group_id in teacher_group_ids]
        teacher_payments = [payment for payment in payments if payment.group_id in teacher_group_ids]
        top_teachers.append({
            "id": teacher.id,
            "full_name": teacher.full_name,
            "color": teacher.color or default_color_for_index(teacher.id or 1),
            "groups": len(teacher_groups),
            "students": len(teacher_students),
            "revenue": sum((payment.amount or Decimal("0")) for payment in teacher_payments) or Decimal("0"),
        })
    top_teachers.sort(key=lambda item: (item["revenue"], item["students"], item["groups"]), reverse=True)

    classroom_usage = defaultdict(int)
    for schedule in schedules_items:
        classroom_usage[schedule.classroom.name] += 1
    classroom_rows = sorted(classroom_usage.items(), key=lambda item: item[1], reverse=True)

    monthly_revenue = []
    cursor = date(end_date.year, end_date.month, 1)
    for _ in range(6):
        month_start = cursor
        if cursor.month == 12:
            month_end = date(cursor.year + 1, 1, 1) - timedelta(days=1)
        else:
            month_end = date(cursor.year, cursor.month + 1, 1) - timedelta(days=1)
        month_total = sum((payment.amount or Decimal("0")) for payment in Payment.query.filter(Payment.payment_date >= month_start, Payment.payment_date <= month_end).all())
        if user.role.name == "teacher" and user.teacher_id:
            group_ids = set(teacher_group_ids(user))
            month_total = sum((payment.amount or Decimal("0")) for payment in Payment.query.filter(Payment.payment_date >= month_start, Payment.payment_date <= month_end, Payment.group_id.in_(group_ids)).all())
        monthly_revenue.append({"label": cursor.strftime("%b %Y"), "value": month_total or Decimal("0")})
        if cursor.month == 1:
            cursor = date(cursor.year - 1, 12, 1)
        else:
            cursor = date(cursor.year, cursor.month - 1, 1)
    monthly_revenue.reverse()

    return {
        "start_date": start_date,
        "end_date": end_date,
        "students_count": students_query.count(),
        "groups_count": len(groups),
        "payments_count": len(payments),
        "lessons_count": len(schedules_items),
        "revenue_total": revenue_total,
        "average_payment": average_payment,
        "pending_balance": pending_balance,
        "attendance_breakdown": attendance_breakdown,
        "attendance_total": attendance_total,
        "attendance_rate": attendance_rate,
        "payment_types": dict(payment_types),
        "top_groups": top_groups[:8],
        "top_teachers": top_teachers[:6],
        "classroom_rows": classroom_rows[:8],
        "monthly_revenue": monthly_revenue,
    }


def render_statistics_pdf(stats: dict):
    def draw(pdf):
        y = pdf_header(pdf, "Statistiques avancees", f"Periode {stats['start_date'].strftime('%d/%m/%Y')} - {stats['end_date'].strftime('%d/%m/%Y')}")
        pdf.setFont("Helvetica", 11)
        lines = [
            f"Etudiants suivis : {stats['students_count']}",
            f"Groupes actifs : {stats['groups_count']}",
            f"Paiements : {stats['payments_count']}",
            f"Cours planifies : {stats['lessons_count']}",
            f"Chiffre d affaires : {format_money(stats['revenue_total'])}",
            f"Panier moyen : {format_money(stats['average_payment'])}",
            f"Reste a encaisser : {format_money(stats['pending_balance'])}",
        ]
        for line in lines:
            pdf.drawString(2 * cm, y, line)
            y -= 0.7 * cm
        y -= 0.4 * cm
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(2 * cm, y, "Top groupes")
        y -= 0.8 * cm
        pdf.setFont("Helvetica", 10)
        for row in stats['top_groups']:
            y = ensure_pdf_page(pdf, y)
            text = f"{row['name']} | Etudiants {row['students']} | CA {format_money(row['revenue'])} | Reste {format_money(row['remaining'])}"
            y = draw_wrapped_text(pdf, text, 2 * cm, y, 16 * cm, font_size=10, leading=14)
        if not stats['top_groups']:
            pdf.drawString(2 * cm, y, "Aucune donnee sur la periode.")

    return pdf_response(
        f"statistiques_{stats['start_date'].isoformat()}_{stats['end_date'].isoformat()}.pdf",
        draw,
    )


def normalize_phone(phone: str | None) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    return digits


def payment_reminder_message(student: Student, enrollment: Enrollment) -> str:
    return (
        f"Bonjour, ceci est un rappel pour {student.full_name}. "
        f"Le reste a payer pour le groupe {enrollment.group.name} est de {format_money(enrollment.remaining_balance)}. "
        f"Merci de contacter le centre pour regulariser le paiement."
    )


def absence_message(student: Student, attendance_item: Attendance) -> str:
    return (
        f"Bonjour, nous vous informons que {student.full_name} a ete marque(e) {attendance_item.status} "
        f"le {attendance_item.attendance_date.strftime('%d/%m/%Y')} pour le groupe {attendance_item.group.name}."
    )


def dispatch_notification(channel: str, phone: str, message: str) -> dict:
    cleaned = normalize_phone(phone)
    if not cleaned:
        return {"status": "error", "provider": "none", "detail": "Numero invalide"}

    if channel == "whatsapp":
        provider = os.getenv("WHATSAPP_PROVIDER", "link").lower()
        if provider == "twilio" and os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN") and os.getenv("WHATSAPP_FROM"):
            try:
                response = requests.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{os.getenv('TWILIO_ACCOUNT_SID')}/Messages.json",
                    data={
                        "From": os.getenv("WHATSAPP_FROM"),
                        "To": f"whatsapp:+{cleaned}",
                        "Body": message,
                    },
                    auth=(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")),
                    timeout=15,
                )
                if response.ok:
                    payload = response.json()
                    return {"status": "sent", "provider": "twilio", "external_id": payload.get("sid", "")}
            except Exception as exc:
                return {"status": "preview", "provider": "wa.me", "preview_url": f"https://wa.me/{cleaned}?text={quote(message)}", "detail": str(exc)}
        if provider == "cloud_api" and os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_NUMBER_ID"):
            try:
                response = requests.post(
                    f"https://graph.facebook.com/v21.0/{os.getenv('WHATSAPP_PHONE_NUMBER_ID')}/messages",
                    headers={
                        "Authorization": f"Bearer {os.getenv('WHATSAPP_TOKEN')}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "messaging_product": "whatsapp",
                        "to": cleaned,
                        "type": "text",
                        "text": {"body": message},
                    },
                    timeout=15,
                )
                if response.ok:
                    payload = response.json()
                    message_id = ""
                    if payload.get("messages"):
                        message_id = payload["messages"][0].get("id", "")
                    return {"status": "sent", "provider": "cloud_api", "external_id": message_id}
            except Exception as exc:
                return {"status": "preview", "provider": "wa.me", "preview_url": f"https://wa.me/{cleaned}?text={quote(message)}", "detail": str(exc)}
        return {"status": "preview", "provider": "wa.me", "preview_url": f"https://wa.me/{cleaned}?text={quote(message)}"}

    provider = os.getenv("SMS_PROVIDER", "simulated").lower()
    if provider == "twilio" and os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN") and os.getenv("SMS_FROM"):
        try:
            response = requests.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{os.getenv('TWILIO_ACCOUNT_SID')}/Messages.json",
                data={
                    "From": os.getenv("SMS_FROM"),
                    "To": f"+{cleaned}",
                    "Body": message,
                },
                auth=(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")),
                timeout=15,
            )
            if response.ok:
                payload = response.json()
                return {"status": "sent", "provider": "twilio", "external_id": payload.get("sid", "")}
        except Exception as exc:
            return {"status": "simulated", "provider": "sms-link", "preview_url": f"sms:+{cleaned}?body={quote(message)}", "detail": str(exc)}
    return {"status": "simulated", "provider": provider or "sms-link", "preview_url": f"sms:+{cleaned}?body={quote(message)}"}


@app.route("/favicon.ico")
def favicon():
    return send_file(app.config["LOGO_PATH"], mimetype="image/png")


@app.route("/")
def index():
    if current_user():
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifier = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter(or_(User.username == identifier, User.email == identifier)).first()
        if user and user.check_password(password) and user.is_active:
            session["user_id"] = user.id
            user.last_login_at = datetime.utcnow()
            db.session.add(ActivityLog(user_name=user.full_name, action="login", entity_type="users", entity_id=user.id, description=f"Connexion de {user.full_name}"))
            db.session.commit()
            flash("Connexion reussie.", "success")
            return redirect(url_for("dashboard"))
        flash("Identifiants invalides.", "error")
    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    user = current_user()
    if user:
        db.session.add(ActivityLog(user_name=user.full_name, action="logout", entity_type="users", entity_id=user.id, description=f"Déconnexion de {user.full_name}"))
        db.session.commit()
    session.clear()
    flash("Vous etes deconnecte.", "success")
    return redirect(url_for("login"))


@app.route("/account/password", methods=["GET", "POST"])
@login_required
def account_password():
    user = current_user()
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        if not user.check_password(current_password):
            flash("Mot de passe actuel incorrect.", "error")
        elif len(new_password) < 4:
            flash("Le nouveau mot de passe doit contenir au moins 4 caractères.", "error")
        elif new_password != confirm_password:
            flash("La confirmation du mot de passe ne correspond pas.", "error")
        else:
            user.set_password(new_password)
            log_activity("update", "users", user.id, f"Mot de passe changé : {user.full_name}")
            db.session.commit()
            flash("Mot de passe mis à jour.", "success")
            return redirect(url_for("dashboard"))
    return render_template("account_password.html")


@app.route("/dashboard")
@login_required
@permission_required("dashboard.view")
def dashboard():
    user = current_user()
    today_date = date.today()

    student_query = filtered_status_query(Student.query, Student, "active")
    group_query = filtered_status_query(Group.query, Group, "active")
    teacher_query = filtered_status_query(Teacher.query, Teacher, "active")
    schedule_query = Schedule.query

    if user.role.name == "teacher" and user.teacher_id:
        group_ids = teacher_group_ids(user)
        student_query = student_query.join(Enrollment).filter(Enrollment.group_id.in_(group_ids)).distinct()
        group_query = group_query.filter(Group.teacher_id == user.teacher_id)
        teacher_query = teacher_query.filter(Teacher.id == user.teacher_id)
        schedule_query = schedule_query.filter(Schedule.teacher_id == user.teacher_id)

    today_schedules = schedules_for_date(schedule_query, today_date)
    occupied_classrooms = sorted({schedule.classroom.name for schedule in today_schedules})
    absences_today = Attendance.query.filter_by(attendance_date=today_date, status="absent")
    if user.role.name == "teacher" and user.teacher_id:
        absences_today = absences_today.filter(Attendance.group_id.in_(teacher_group_ids(user)))

    selected_schedule = None
    selected_group_enrollments = []
    selected_attendance_items = []
    selected_attendance_map = {}
    pending_enrollments = []
    selected_group = None
    selected_schedule_id = request.args.get("schedule_id", type=int)

    if selected_schedule_id:
        candidate_schedule = db.session.get(Schedule, selected_schedule_id)
        if candidate_schedule and any(item.id == candidate_schedule.id for item in today_schedules):
            selected_schedule = candidate_schedule

    if selected_schedule is None and today_schedules:
        selected_schedule = today_schedules[0]

    if selected_schedule is not None:
        selected_group = selected_schedule.group
        selected_group_enrollments = selected_group.active_enrollments
        selected_attendance_items = Attendance.query.filter_by(
            group_id=selected_group.id,
            schedule_id=selected_schedule.id,
            attendance_date=today_date,
        ).order_by(Attendance.id.desc()).all()
        selected_attendance_map = {item.student_id: item for item in selected_attendance_items}
        pending_enrollments = [item for item in selected_group_enrollments if item.student_id not in selected_attendance_map]

    payments_today = Payment.query.filter_by(payment_date=today_date)
    if not user.has_permission("payments.view"):
        payments_today = []
    else:
        payments_today = payments_today.order_by(Payment.id.desc()).limit(5).all()

    month_start = date(today_date.year, today_date.month, 1)
    month_end = today_date
    monthly_payments = Payment.query.filter(Payment.payment_date >= month_start, Payment.payment_date <= month_end)
    if user.role.name == "teacher" and user.teacher_id:
        monthly_payments = monthly_payments.filter(Payment.group_id.in_(teacher_group_ids(user)))
    monthly_revenue = sum((item.amount or Decimal("0")) for item in monthly_payments.all()) or Decimal("0")

    due_rows = monthly_due_rows(today_date.month, today_date.year)
    if user.role.name == "teacher" and user.teacher_id:
        allowed = set(teacher_group_ids(user))
        due_rows = [row for row in due_rows if row["group"].id in allowed]

    counts = {
        "students": student_query.count(),
        "teachers": teacher_query.count(),
        "groups": group_query.count(),
        "today_courses": len(today_schedules),
        "occupied_classrooms": len(occupied_classrooms),
        "absences_today": absences_today.count() if hasattr(absences_today, "count") else 0,
        "payments_today": len(payments_today) if isinstance(payments_today, list) else payments_today.count(),
        "monthly_revenue": monthly_revenue,
        "monthly_unpaid": sum(1 for row in due_rows if row["is_unpaid"]),
        "monthly_partial": sum(1 for row in due_rows if row["is_partial"]),
    }

    recent_logs = ActivityLog.query.order_by(ActivityLog.created_at.desc()).limit(8).all()

    return render_template(
        "dashboard.html",
        counts=counts,
        today_schedules=today_schedules,
        occupied_classrooms=occupied_classrooms,
        payments_today=payments_today if isinstance(payments_today, list) else payments_today.all(),
        unpaid_items=unpaid_enrollments(7) if user.has_permission("payments.view") else [],
        due_rows=due_rows[:6] if user.has_permission("payments.view") else [],
        recent_logs=recent_logs,
        selected_schedule=selected_schedule,
        selected_group=selected_group,
        selected_group_enrollments=selected_group_enrollments,
        selected_attendance_items=selected_attendance_items,
        selected_attendance_map=selected_attendance_map,
        pending_enrollments=pending_enrollments,
        today_date=today_date,
    )


@app.route("/dashboard/attendance/quick", methods=["POST"])
@login_required
@permission_required("attendance.manage")
def dashboard_quick_attendance():
    today_date = date.today()
    schedule_id = request.form.get("schedule_id", type=int)
    student_id = request.form.get("student_id", type=int)
    status = (request.form.get("status") or "present").strip().lower()
    if status not in {"present", "absent"}:
        status = "present"

    schedule = db.session.get(Schedule, schedule_id) if schedule_id else None
    student = db.session.get(Student, student_id) if student_id else None
    if not schedule or not student:
        flash("Cours ou étudiant introuvable.", "error")
        return redirect(url_for("dashboard"))

    group = schedule.group
    group_access_or_404(group)
    allowed_student_ids = {item.student_id for item in group.active_enrollments}
    if student.id not in allowed_student_ids:
        flash("Cet étudiant n'est pas inscrit dans ce groupe.", "error")
        return redirect(url_for("dashboard", schedule_id=schedule.id) + "#presence-board")

    attendance_item = Attendance.query.filter_by(
        student_id=student.id,
        group_id=group.id,
        schedule_id=schedule.id,
        attendance_date=today_date,
    ).first()
    if attendance_item:
        attendance_item.status = status
        attendance_item.marked_by = current_user().username
        attendance_item.observation = "Marqué depuis le tableau de bord"
        log_activity("update", "attendance", attendance_item.id, f"Présence rapide modifiée pour étudiant #{student.id}")
    else:
        attendance_item = Attendance(
            student_id=student.id,
            group_id=group.id,
            schedule_id=schedule.id,
            attendance_date=today_date,
            status=status,
            observation="Marqué depuis le tableau de bord",
            marked_by=current_user().username,
        )
        db.session.add(attendance_item)
        db.session.flush()
        log_activity("create", "attendance", attendance_item.id, f"Présence rapide enregistrée pour étudiant #{student.id}")
    db.session.commit()
    flash(f"{student.full_name} marqué(e) {status}.", "success")
    return redirect(url_for("dashboard", schedule_id=schedule.id) + "#presence-board")


@app.route("/search")
@login_required
def global_search():
    q = request.args.get("q", "").strip()
    user = current_user()
    results = {
        "students": [],
        "teachers": [],
        "groups": [],
        "payments": [],
        "receipts": [],
        "certificates": [],
    }

    if q:
        pattern = f"%{q}%"

        if user.has_permission("students.view"):
            student_query = Student.query
            if user.role.name == "teacher":
                group_ids = teacher_group_ids(user)
                student_query = student_query.join(Enrollment).filter(Enrollment.group_id.in_(group_ids)).distinct()
            results["students"] = (
                student_query.filter(
                    or_(
                        Student.full_name.ilike(pattern),
                        Student.phone.ilike(pattern),
                        Student.student_code.ilike(pattern),
                        Student.email.ilike(pattern),
                    )
                )
                .order_by(Student.full_name.asc())
                .limit(8)
                .all()
            )

        if user.has_permission("teachers.view"):
            teacher_query = Teacher.query
            if user.role.name == "teacher" and user.teacher_id:
                teacher_query = teacher_query.filter(Teacher.id == user.teacher_id)
            results["teachers"] = (
                teacher_query.filter(
                    or_(
                        Teacher.full_name.ilike(pattern),
                        Teacher.phone.ilike(pattern),
                        Teacher.email.ilike(pattern),
                        Teacher.teacher_code.ilike(pattern),
                    )
                )
                .order_by(Teacher.full_name.asc())
                .limit(8)
                .all()
            )

        if user.has_permission("groups.view"):
            group_query = Group.query
            if user.role.name == "teacher":
                group_query = group_query.filter(Group.id.in_(teacher_group_ids(user)))
            results["groups"] = (
                group_query.outerjoin(Teacher).outerjoin(Level).outerjoin(Subject).outerjoin(Classroom)
                .filter(
                    or_(
                        Group.name.ilike(pattern),
                        Group.group_code.ilike(pattern),
                        Teacher.full_name.ilike(pattern),
                        Level.name.ilike(pattern),
                        Subject.name.ilike(pattern),
                        Classroom.name.ilike(pattern),
                    )
                )
                .order_by(Group.name.asc())
                .distinct()
                .limit(8)
                .all()
            )

        if user.has_permission("payments.view"):
            payment_query = Payment.query.join(Student).join(Group)
            if user.role.name == "teacher" and user.teacher_id:
                payment_query = payment_query.filter(Payment.group_id.in_(teacher_group_ids(user)))
            results["payments"] = (
                payment_query.filter(
                    or_(
                        Student.full_name.ilike(pattern),
                        Group.name.ilike(pattern),
                        Payment.reference_no.ilike(pattern),
                        Payment.received_by.ilike(pattern),
                        cast(Payment.amount, db.String).ilike(pattern),
                    )
                )
                .order_by(Payment.payment_date.desc(), Payment.id.desc())
                .limit(8)
                .all()
            )
            receipt_query = Receipt.query.join(Payment).join(Student).join(Group)
            if user.role.name == "teacher" and user.teacher_id:
                receipt_query = receipt_query.filter(Payment.group_id.in_(teacher_group_ids(user)))
            results["receipts"] = (
                receipt_query.filter(
                    or_(
                        Receipt.receipt_no.ilike(pattern),
                        Student.full_name.ilike(pattern),
                        Group.name.ilike(pattern),
                    )
                )
                .order_by(Receipt.issue_date.desc(), Receipt.id.desc())
                .limit(8)
                .all()
            )

        if user.has_permission("certificates.manage"):
            certificate_query = Certificate.query.join(Student).join(Group)
            if user.role.name == "teacher" and user.teacher_id:
                certificate_query = certificate_query.filter(Certificate.group_id.in_(teacher_group_ids(user)))
            results["certificates"] = (
                certificate_query.filter(
                    or_(
                        Certificate.certificate_no.ilike(pattern),
                        Student.full_name.ilike(pattern),
                        Group.name.ilike(pattern),
                        Certificate.certificate_type.ilike(pattern),
                    )
                )
                .order_by(Certificate.issue_date.desc(), Certificate.id.desc())
                .limit(8)
                .all()
            )

    total_results = sum(len(items) for items in results.values())
    return render_template("search_results.html", q=q, results=results, total_results=total_results)


@app.route("/students")
@login_required
@permission_required("students.view")
def students():
    q = request.args.get("q", "").strip()
    status_filter = request.args.get("status", "active")
    group_id = request.args.get("group_id", type=int)
    level_id = request.args.get("level_id", type=int)
    payment_filter = request.args.get("payment_filter", "all").strip()

    query = Student.query
    if status_filter == "active":
        query = query.filter(Student.status == "active")
    elif status_filter == "suspended":
        query = query.filter(Student.status.in_(["suspended", "inactive"]))
    elif status_filter == "terminated":
        query = query.filter(Student.status.in_(["terminated", "finished"]))
    elif status_filter == "archived":
        query = query.filter(Student.status == "archived")
    elif status_filter == "all":
        query = query
    else:
        query = query.filter(Student.status == "active")

    user = current_user()
    groups_query = filtered_status_query(Group.query, Group, "active")
    levels_query = filtered_status_query(Level.query, Level, "active")
    if user.role.name == "teacher":
        group_ids = teacher_group_ids(user)
        query = query.join(Enrollment).filter(Enrollment.group_id.in_(group_ids)).distinct()
        groups_query = groups_query.filter(Group.id.in_(group_ids))
        levels_query = levels_query.join(Group).filter(Group.id.in_(group_ids)).distinct()

    if group_id:
        query = query.join(Enrollment, Enrollment.student_id == Student.id).filter(Enrollment.group_id == group_id).distinct()
    if level_id:
        query = query.join(Enrollment, Enrollment.student_id == Student.id).join(Group, Enrollment.group_id == Group.id).filter(Group.level_id == level_id).distinct()
    if q:
        query = query.filter(
            or_(
                Student.full_name.ilike(f"%{q}%"),
                Student.phone.ilike(f"%{q}%"),
                Student.student_code.ilike(f"%{q}%"),
                Student.parent_phone.ilike(f"%{q}%"),
            )
        )

    students_list = query.order_by(Student.full_name.asc()).all()
    if payment_filter != "all":
        filtered = []
        for item in students_list:
            next_date = item.next_payment_date
            if payment_filter == "late" and next_date and next_date < date.today():
                filtered.append(item)
            elif payment_filter == "upcoming" and next_date and 0 <= (next_date - date.today()).days <= 7:
                filtered.append(item)
            elif payment_filter == "current" and next_date and (next_date - date.today()).days > 7:
                filtered.append(item)
            elif payment_filter == "none" and not next_date:
                filtered.append(item)
        students_list = filtered

    groups_list = groups_query.order_by(Group.name.asc()).all()
    levels_list = levels_query.order_by(Level.order_no.asc(), Level.name.asc()).all()
    return render_template(
        "students_list.html",
        students=students_list,
        q=q,
        status_filter=status_filter,
        group_id=group_id,
        level_id=level_id,
        payment_filter=payment_filter,
        groups_list=groups_list,
        levels_list=levels_list,
    )


@app.route("/students/new", methods=["GET", "POST"])
@login_required
@permission_required("students.manage")
def student_create():
    available_groups = filtered_status_query(Group.query, Group, "active").order_by(Group.name.asc()).all()
    if request.method == "POST":
        registration_date = parse_date(request.form.get("registration_date"), date.today())
        student = Student(
            student_code=generate_code("STU", Student, "student_code"),
            full_name=request.form.get("full_name", "").strip(),
            phone=request.form.get("phone", "").strip(),
            parent_phone=request.form.get("parent_phone", "").strip(),
            email=request.form.get("email", "").strip(),
            address=request.form.get("address", "").strip(),
            registration_date=registration_date,
            status=request.form.get("status", "active"),
            note=request.form.get("note", "").strip(),
        )
        db.session.add(student)
        db.session.flush()

        group_id = request.form.get("group_id", "").strip()
        if group_id:
            group = db.session.get(Group, int(group_id))
            if group and group.status != "archived":
                enrollment = Enrollment(
                    student_id=student.id,
                    group_id=group.id,
                    enrollment_date=registration_date,
                    price=group.course_price or Decimal("0"),
                    discount=Decimal("0"),
                    final_price=group.course_price or Decimal("0"),
                    payment_status="unpaid",
                    status="active",
                    note="Inscription creee depuis la fiche etudiant.",
                )
                db.session.add(enrollment)

        log_activity("create", "students", student.id, f"Étudiant ajouté : {student.full_name}")
        db.session.commit()
        flash("Etudiant ajoute.", "success")
        return redirect(url_for("student_detail", student_id=student.id))
    return render_template("student_form.html", student=None, groups=available_groups, selected_group_id=None)


@app.route("/students/<int:student_id>")
@login_required
@permission_required("students.view")
def student_detail(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    student_access_or_404(student)
    return render_template("student_detail.html", student=student)


@app.route("/students/<int:student_id>/card")
@login_required
@permission_required("students.view")
def student_card(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    student_access_or_404(student)
    return render_template("student_card.html", student=student)


@app.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("students.manage")
def student_edit(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    available_groups = filtered_status_query(Group.query, Group, "active").order_by(Group.name.asc()).all()
    selected_group_id = student.active_enrollments[0].group_id if student.active_enrollments else None
    if request.method == "POST":
        student.full_name = request.form.get("full_name", "").strip()
        student.phone = request.form.get("phone", "").strip()
        student.parent_phone = request.form.get("parent_phone", "").strip()
        student.email = request.form.get("email", "").strip()
        student.address = request.form.get("address", "").strip()
        student.registration_date = parse_date(request.form.get("registration_date"), student.registration_date)
        student.status = request.form.get("status", student.status)
        student.note = request.form.get("note", "").strip()

        group_id = request.form.get("group_id", "").strip()
        active_enrollments = student.active_enrollments
        if group_id:
            group = db.session.get(Group, int(group_id))
            if group and group.status != "archived":
                matching = next((item for item in active_enrollments if item.group_id == group.id), None)
                if not matching:
                    if len(active_enrollments) == 1:
                        active_enrollments[0].group_id = group.id
                        active_enrollments[0].price = group.course_price or Decimal("0")
                        active_enrollments[0].final_price = (group.course_price or Decimal("0")) - (active_enrollments[0].discount or Decimal("0"))
                        refresh_enrollment_status(active_enrollments[0])
                    else:
                        enrollment = Enrollment(
                            student_id=student.id,
                            group_id=group.id,
                            enrollment_date=student.registration_date or date.today(),
                            price=group.course_price or Decimal("0"),
                            discount=Decimal("0"),
                            final_price=group.course_price or Decimal("0"),
                            payment_status="unpaid",
                            status="active",
                            note="Inscription ajoutee depuis la fiche etudiant.",
                        )
                        db.session.add(enrollment)
                selected_group_id = group.id
        log_activity("update", "students", student.id, f"Étudiant modifié : {student.full_name}")
        db.session.commit()
        flash("Etudiant modifie.", "success")
        return redirect(url_for("student_detail", student_id=student.id))
    return render_template("student_form.html", student=student, groups=available_groups, selected_group_id=selected_group_id)


@app.route("/teachers")
@login_required
@permission_required("teachers.view")
def teachers():
    q = request.args.get("q", "").strip()
    status_filter = request.args.get("status", "active")
    query = filtered_status_query(Teacher.query, Teacher, status_filter)
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id:
        query = query.filter_by(id=user.teacher_id)
    if q:
        query = query.filter(or_(Teacher.full_name.ilike(f"%{q}%"), Teacher.teacher_code.ilike(f"%{q}%")))
    return render_template("teachers_list.html", teachers=query.order_by(Teacher.full_name.asc()).all(), q=q, status_filter=status_filter)


@app.route("/teachers/<int:teacher_id>")
@login_required
@permission_required("teachers.view")
def teacher_detail(teacher_id: int):
    teacher = db.session.get(Teacher, teacher_id) or abort(404)
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id != teacher.id:
        abort(403)
    groups_query = filtered_status_query(Group.query.filter_by(teacher_id=teacher.id), Group, "active")
    groups_list = groups_query.order_by(Group.name.asc()).all()
    schedules_list = Schedule.query.filter_by(teacher_id=teacher.id).order_by(Schedule.lesson_date.asc(), Schedule.start_time.asc()).all()
    return render_template("teacher_detail.html", teacher=teacher, groups=groups_list, schedules=schedules_list)

@app.route("/teachers/new", methods=["GET", "POST"])
@login_required
@permission_required("teachers.manage")
def teacher_create():
    if request.method == "POST":
        teacher = Teacher(
            teacher_code=generate_code("PROF", Teacher, "teacher_code"),
            full_name=request.form.get("full_name", "").strip(),
            phone=request.form.get("phone", "").strip(),
            email=request.form.get("email", "").strip(),
            address=request.form.get("address", "").strip(),
            specialization=request.form.get("specialization", "").strip(),
            salary_type=request.form.get("salary_type", "monthly"),
            salary_value=decimal_value(request.form.get("salary_value")),
            availability_note=request.form.get("availability_note", "").strip(),
            color=normalize_hex_color(request.form.get("color"), default_color_for_index((Teacher.query.count() or 0) + 1)),
            status=request.form.get("status", "active"),
        )
        db.session.add(teacher)
        log_activity("create", "teachers", teacher.id, f"Professeur ajouté : {teacher.full_name}")
        db.session.commit()
        flash("Professeur ajoute.", "success")
        return redirect(url_for("teachers"))
    return render_template("teacher_form.html", teacher=None)


@app.route("/teachers/<int:teacher_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("teachers.manage")
def teacher_edit(teacher_id: int):
    teacher = db.session.get(Teacher, teacher_id) or abort(404)
    if request.method == "POST":
        teacher.full_name = request.form.get("full_name", "").strip()
        teacher.phone = request.form.get("phone", "").strip()
        teacher.email = request.form.get("email", "").strip()
        teacher.address = request.form.get("address", "").strip()
        teacher.specialization = request.form.get("specialization", "").strip()
        teacher.salary_type = request.form.get("salary_type", "monthly")
        teacher.salary_value = decimal_value(request.form.get("salary_value"))
        teacher.availability_note = request.form.get("availability_note", "").strip()
        teacher.color = normalize_hex_color(request.form.get("color"), teacher.color or default_color_for_index(teacher.id or 1))
        teacher.status = request.form.get("status", "active")
        log_activity("update", "teachers", teacher.id, f"Professeur modifié : {teacher.full_name}")
        db.session.commit()
        flash("Professeur modifie.", "success")
        return redirect(url_for("teachers"))
    return render_template("teacher_form.html", teacher=teacher)


@app.route("/subjects", methods=["GET"])
@login_required
@permission_required("subjects.manage")
def subjects():
    status_filter = request.args.get("status", "active")
    items = filtered_status_query(Subject.query, Subject, status_filter).order_by(Subject.name.asc()).all()
    return render_template("subjects_list.html", subjects=items, status_filter=status_filter)


@app.route("/subjects/new", methods=["GET", "POST"])
@login_required
@permission_required("subjects.manage")
def subject_create():
    if request.method == "POST":
        subject = Subject(
            name=request.form.get("name", "").strip(),
            description=request.form.get("description", "").strip(),
            status=request.form.get("status", "active"),
        )
        db.session.add(subject)
        log_activity("create", "subjects", subject.id, f"Matière ajoutée : {subject.name}")
        db.session.commit()
        flash("Matiere ajoutee.", "success")
        return redirect(url_for("subjects"))
    return render_template("subject_form.html", subject=None)


@app.route("/subjects/<int:subject_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("subjects.manage")
def subject_edit(subject_id: int):
    subject = db.session.get(Subject, subject_id) or abort(404)
    if request.method == "POST":
        subject.name = request.form.get("name", "").strip()
        subject.description = request.form.get("description", "").strip()
        subject.status = request.form.get("status", "active")
        log_activity("update", "subjects", subject.id, f"Matière modifiée : {subject.name}")
        db.session.commit()
        flash("Matiere modifiee.", "success")
        return redirect(url_for("subjects"))
    return render_template("subject_form.html", subject=subject)


@app.route("/levels", methods=["GET"])
@login_required
@permission_required("levels.manage")
def levels():
    status_filter = request.args.get("status", "active")
    items = filtered_status_query(Level.query, Level, status_filter).order_by(Level.order_no.asc()).all()
    return render_template("levels_list.html", levels=items, status_filter=status_filter)


@app.route("/levels/new", methods=["GET", "POST"])
@login_required
@permission_required("levels.manage")
def level_create():
    subjects = Subject.query.order_by(Subject.name.asc()).all()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Le nom du niveau est obligatoire.", "error")
            return render_template("level_form.html", level=None, subjects=subjects)

        subject_id = first_subject_id()
        if not subject_id:
            flash("Ajoute d abord une matiere avant de creer un niveau.", "error")
            return redirect(url_for("subjects"))

        existing = Level.query.filter(func.lower(Level.name) == name.lower()).order_by(Level.order_no.asc(), Level.id.asc()).first()
        if existing:
            existing.description = request.form.get("description", "").strip()
            existing.order_no = int(request.form.get("order_no") or existing.order_no or 1)
            existing.status = request.form.get("status", existing.status or "active")
            log_activity("update", "levels", existing.id, f"Niveau harmonise : {existing.name}")
            db.session.commit()
            flash("Ce niveau existe deja. La fiche a ete harmonisee.", "success")
            return redirect(url_for("levels"))

        level = Level(
            subject_id=subject_id,
            name=name,
            description=request.form.get("description", "").strip(),
            order_no=int(request.form.get("order_no") or 1),
            status=request.form.get("status", "active"),
        )
        db.session.add(level)
        db.session.flush()
        log_activity("create", "levels", level.id, f"Niveau ajoute : {level.name}")
        db.session.commit()
        flash("Niveau ajoute.", "success")
        return redirect(url_for("levels"))
    return render_template("level_form.html", level=None, subjects=subjects)


@app.route("/levels/<int:level_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("levels.manage")
def level_edit(level_id: int):
    level = db.session.get(Level, level_id) or abort(404)
    subjects = Subject.query.order_by(Subject.name.asc()).all()
    if request.method == "POST":
        new_name = request.form.get("name", "").strip()
        if not new_name:
            flash("Le nom du niveau est obligatoire.", "error")
            return render_template("level_form.html", level=level, subjects=subjects)

        description = request.form.get("description", "").strip()
        order_no = int(request.form.get("order_no") or 1)
        status = request.form.get("status", "active")

        existing = (
            Level.query.filter(func.lower(Level.name) == new_name.lower(), Level.id != level.id)
            .order_by(Level.order_no.asc(), Level.id.asc())
            .first()
        )
        if existing:
            Group.query.filter_by(level_id=level.id).update({Group.level_id: existing.id}, synchronize_session=False)
            existing.description = description or existing.description
            existing.order_no = order_no
            existing.status = status
            old_name = level.name
            db.session.delete(level)
            log_activity("update", "levels", existing.id, f"Niveau fusionne : {old_name} -> {existing.name}")
            db.session.commit()
            flash("Niveau fusionne avec un niveau deja existant du meme nom.", "success")
            return redirect(url_for("levels"))

        level.name = new_name
        level.description = description
        level.order_no = order_no
        level.status = status
        if not level.subject_id:
            level.subject_id = first_subject_id()
        log_activity("update", "levels", level.id, f"Niveau modifie : {level.name}")
        db.session.commit()
        flash("Niveau modifie.", "success")
        return redirect(url_for("levels"))
    return render_template("level_form.html", level=level, subjects=subjects)


@app.route("/classrooms")
@login_required
@permission_required("classrooms.manage")
def classrooms():
    today_date = date.today()
    status_filter = request.args.get("status", "active")
    classrooms_list = filtered_status_query(Classroom.query, Classroom, status_filter).order_by(Classroom.name.asc()).all()
    occupied_ids = {schedule.classroom_id for schedule in schedules_for_date(Schedule.query, today_date)}
    return render_template("classrooms_list.html", classrooms=classrooms_list, occupied_ids=occupied_ids, status_filter=status_filter)




@app.route("/classrooms/calendar")
@login_required
@permission_required("classrooms.manage")
def classrooms_calendar():
    week_start_arg = request.args.get("week_start")
    selected_room_id = request.args.get("classroom_id", type=int)
    if week_start_arg:
        try:
            week_start = datetime.strptime(week_start_arg, "%Y-%m-%d").date()
        except ValueError:
            week_start = date.today() - timedelta(days=date.today().weekday())
    else:
        week_start = date.today() - timedelta(days=date.today().weekday())
    week_end = week_start + timedelta(days=6)

    classrooms_query = Classroom.query.filter_by(status="active").order_by(Classroom.name.asc())
    if selected_room_id:
        classrooms_list = classrooms_query.filter(Classroom.id == selected_room_id).all()
    else:
        classrooms_list = classrooms_query.all()

    classroom_ids = [item.id for item in classrooms_list]
    schedules_query = Schedule.query
    if classroom_ids:
        schedules_query = schedules_query.filter(Schedule.classroom_id.in_(classroom_ids))
    else:
        schedules_query = schedules_query.filter(db.text("0=1"))
    schedules_items = schedules_query.order_by(Schedule.start_time.asc()).all()

    week_dates = [week_start + timedelta(days=index) for index in range(7)]
    calendar_map = {classroom.id: {day_item: [] for day_item in week_dates} for classroom in classrooms_list}
    for schedule in schedules_items:
        for day_item in week_dates:
            if schedule.classroom_id in calendar_map and schedule_occurs_on(schedule, day_item):
                calendar_map[schedule.classroom_id][day_item].append(schedule)

    previous_week = week_start - timedelta(days=7)
    next_week = week_start + timedelta(days=7)
    return render_template(
        "classrooms_calendar.html",
        classrooms=classrooms_list,
        all_classrooms=Classroom.query.filter_by(status="active").order_by(Classroom.name.asc()).all(),
        week_dates=week_dates,
        calendar_map=calendar_map,
        week_start=week_start,
        week_end=week_end,
        previous_week=previous_week,
        next_week=next_week,
        selected_room_id=selected_room_id,
    )

@app.route("/classrooms/new", methods=["GET", "POST"])
@login_required
@permission_required("classrooms.manage")
def classroom_create():
    if request.method == "POST":
        classroom = Classroom(
            name=request.form.get("name", "").strip(),
            capacity=int(request.form.get("capacity") or 20),
            location=request.form.get("location", "").strip(),
            note=request.form.get("note", "").strip(),
            status=request.form.get("status", "active"),
        )
        db.session.add(classroom)
        log_activity("create", "classrooms", classroom.id, f"Salle ajoutée : {classroom.name}")
        db.session.commit()
        flash("Salle ajoutee.", "success")
        return redirect(url_for("classrooms"))
    return render_template("classroom_form.html", classroom=None)


@app.route("/classrooms/<int:classroom_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("classrooms.manage")
def classroom_edit(classroom_id: int):
    classroom = db.session.get(Classroom, classroom_id) or abort(404)
    if request.method == "POST":
        classroom.name = request.form.get("name", "").strip()
        classroom.capacity = int(request.form.get("capacity") or 20)
        classroom.location = request.form.get("location", "").strip()
        classroom.note = request.form.get("note", "").strip()
        classroom.status = request.form.get("status", "active")
        log_activity("update", "classrooms", classroom.id, f"Salle modifiée : {classroom.name}")
        db.session.commit()
        flash("Salle modifiee.", "success")
        return redirect(url_for("classrooms"))
    return render_template("classroom_form.html", classroom=classroom)


@app.route("/groups")
@login_required
@permission_required("groups.view")
def groups():
    q = request.args.get("q", "").strip()
    status_filter = request.args.get("status", "active")
    query = filtered_status_query(Group.query, Group, status_filter)
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id:
        query = query.filter_by(teacher_id=user.teacher_id)
    if q:
        query = query.filter(or_(Group.name.ilike(f"%{q}%"), Group.group_code.ilike(f"%{q}%")))
    return render_template("groups_list.html", groups=query.order_by(Group.name.asc()).all(), q=q, status_filter=status_filter)


@app.route("/groups/new", methods=["GET", "POST"])
@login_required
@permission_required("groups.manage")
def group_create():
    subjects = Subject.query.order_by(Subject.name.asc()).all()
    levels = Level.query.order_by(Level.order_no.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()
    if request.method == "POST":
        teacher_id = int(request.form.get("teacher_id"))
        classroom_id = int(request.form.get("classroom_id"))
        try:
            slots = []
            for prefix in schedule_slot_prefixes():
                slot = extract_schedule_form_slot(prefix, teacher_id, classroom_id)
                if slot:
                    slots.append(slot)
            group = Group(
                group_code=generate_code("GRP", Group, "group_code"),
                name=request.form.get("name", "").strip(),
                subject_id=int(request.form.get("subject_id")),
                level_id=int(request.form.get("level_id")),
                teacher_id=teacher_id,
                classroom_id=classroom_id,
                max_students=int(request.form.get("max_students") or 20),
                course_price=decimal_value(request.form.get("course_price")),
                start_date=parse_date(request.form.get("start_date")),
                end_date=parse_date(request.form.get("end_date")),
                status=request.form.get("status", "active"),
                note=request.form.get("note", "").strip(),
                color=normalize_hex_color(request.form.get("color"), default_color_for_index((Group.query.count() or 0) + 1)),
            )
            db.session.add(group)
            db.session.flush()
            save_group_schedule_slots(group, slots)
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            return render_template("group_form.html", group=None, subjects=subjects, levels=levels, teachers=teachers, classrooms=classrooms, weekday_options=WEEKDAY_OPTIONS, today=date.today(), group_slot_count=GROUP_SLOT_COUNT)
        log_activity("create", "groups", group.id, f"Groupe ajouté : {group.name}")
        db.session.commit()
        flash("Groupe ajoute.", "success")
        return redirect(url_for("groups"))
    return render_template("group_form.html", group=None, subjects=subjects, levels=levels, teachers=teachers, classrooms=classrooms, weekday_options=WEEKDAY_OPTIONS, today=date.today(), group_slot_count=GROUP_SLOT_COUNT)


@app.route("/groups/<int:group_id>")
@login_required
@permission_required("groups.view")
def group_detail(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    return render_template("group_detail.html", group=group)


@app.route("/groups/<int:group_id>/students")
@login_required
@permission_required("groups.view")
def group_students(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    selected_date = parse_date(request.args.get("date"), date.today())
    enrollments = group.active_enrollments
    total_remaining = sum((item.remaining_balance or Decimal("0")) for item in enrollments) or Decimal("0")
    attendance_items = Attendance.query.filter_by(group_id=group.id).order_by(Attendance.attendance_date.desc(), Attendance.id.desc()).limit(50).all()
    payment_items = Payment.query.filter_by(group_id=group.id).order_by(Payment.payment_date.desc(), Payment.id.desc()).limit(50).all()
    attendance_breakdown = {"present": 0, "absent": 0, "late": 0, "excused": 0}
    for item in attendance_items:
        attendance_breakdown[item.status] = attendance_breakdown.get(item.status, 0) + 1
    total_group_paid = sum((item.amount or Decimal("0")) for item in payment_items) or Decimal("0")
    return render_template(
        "group_students.html",
        group=group,
        selected_date=selected_date,
        enrollments=enrollments,
        total_remaining=total_remaining,
        attendance_items=attendance_items,
        payment_items=payment_items,
        attendance_breakdown=attendance_breakdown,
        total_group_paid=total_group_paid,
    )


@app.route("/groups/<int:group_id>/students/pdf")
@login_required
@permission_required("groups.view")
def group_students_pdf(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    return render_group_students_pdf(group)


@app.route("/groups/<int:group_id>/attendance/pdf")
@login_required
@permission_required("attendance.view")
def group_attendance_pdf(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    items = Attendance.query.filter_by(group_id=group.id).order_by(Attendance.attendance_date.desc(), Attendance.id.desc()).all()
    return render_group_attendance_pdf(group, items)


@app.route("/groups/<int:group_id>/attendance-sheet")
@login_required
@permission_required("attendance.view")
def group_attendance_sheet(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    selected_date = parse_date(request.args.get("date"), date.today())
    existing_items = Attendance.query.filter_by(group_id=group.id, attendance_date=selected_date).all()
    existing_by_student = {item.student_id: item for item in existing_items}
    return render_template(
        "attendance_sheet_print.html",
        group=group,
        selected_date=selected_date,
        enrollments=group.active_enrollments,
        existing_by_student=existing_by_student,
        weekday_labels=WEEKDAY_LABELS,
    )


@app.route("/groups/<int:group_id>/attendance-sheet/pdf")
@login_required
@permission_required("attendance.view")
def group_attendance_sheet_pdf(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    selected_date = parse_date(request.args.get("date"), date.today())
    return render_group_attendance_sheet_pdf(group, selected_date)


@app.route("/groups/<int:group_id>/payments/pdf")
@login_required
@permission_required("payments.view")
def group_payments_pdf(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    group_access_or_404(group)
    items = Payment.query.filter_by(group_id=group.id).order_by(Payment.payment_date.desc(), Payment.id.desc()).all()
    return render_group_payments_pdf(group, items)


@app.route("/groups/<int:group_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("groups.manage")
def group_edit(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    subjects = Subject.query.order_by(Subject.name.asc()).all()
    levels = Level.query.order_by(Level.order_no.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()
    if request.method == "POST":
        teacher_id = int(request.form.get("teacher_id"))
        classroom_id = int(request.form.get("classroom_id"))
        try:
            slots = []
            for prefix in schedule_slot_prefixes():
                slot = extract_schedule_form_slot(prefix, teacher_id, classroom_id)
                if slot:
                    slots.append(slot)
            group.name = request.form.get("name", "").strip()
            group.subject_id = int(request.form.get("subject_id"))
            group.level_id = int(request.form.get("level_id"))
            group.teacher_id = teacher_id
            group.classroom_id = classroom_id
            group.max_students = int(request.form.get("max_students") or 20)
            group.course_price = decimal_value(request.form.get("course_price"))
            group.start_date = parse_date(request.form.get("start_date"))
            group.end_date = parse_date(request.form.get("end_date"))
            group.status = request.form.get("status", "active")
            group.note = request.form.get("note", "").strip()
            group.color = normalize_hex_color(request.form.get("color"), group.color or default_color_for_index(group.id or 1))
            save_group_schedule_slots(group, slots)
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            return render_template("group_form.html", group=group, subjects=subjects, levels=levels, teachers=teachers, classrooms=classrooms, weekday_options=WEEKDAY_OPTIONS, today=date.today(), group_slot_count=GROUP_SLOT_COUNT)
        log_activity("update", "groups", group.id, f"Groupe modifié : {group.name}")
        db.session.commit()
        flash("Groupe modifie.", "success")
        return redirect(url_for("group_detail", group_id=group.id))
    return render_template("group_form.html", group=group, subjects=subjects, levels=levels, teachers=teachers, classrooms=classrooms, weekday_options=WEEKDAY_OPTIONS, today=date.today(), group_slot_count=GROUP_SLOT_COUNT)


@app.route("/enrollments/new", methods=["GET", "POST"])
@login_required
@permission_required("students.manage")
def enrollment_create():
    students = Student.query.order_by(Student.full_name.asc()).all()
    groups_list = Group.query.order_by(Group.name.asc()).all()
    student_id = request.args.get("student_id", type=int)
    group_id = request.args.get("group_id", type=int)
    if request.method == "POST":
        student_id_value = int(request.form.get("student_id"))
        group = db.session.get(Group, int(request.form.get("group_id"))) or abort(404)
        duplicate = active_duplicate_enrollment(student_id_value, group.id)
        if duplicate:
            flash("Cet étudiant est déjà inscrit dans ce groupe.", "error")
            return render_template("enrollment_form.html", enrollment=None, students=students, groups=groups_list, student_id=student_id_value, group_id=group.id, today=date.today())
        price = decimal_value(request.form.get("price"), Decimal(group.course_price or 0))
        discount = decimal_value(request.form.get("discount"))
        enrollment = Enrollment(
            student_id=student_id_value,
            group_id=group.id,
            enrollment_date=parse_date(request.form.get("enrollment_date"), date.today()),
            price=price,
            discount=discount,
            final_price=price - discount,
            payment_status=request.form.get("payment_status", "unpaid"),
            status=request.form.get("status", "active"),
            note=request.form.get("note", "").strip(),
        )
        db.session.add(enrollment)
        db.session.flush()
        log_activity("create", "enrollments", enrollment.id, f"Inscription ajoutée : {enrollment.enrollment_no}")
        db.session.commit()
        flash(f"Inscription {enrollment.enrollment_no} ajoutee.", "success")
        return redirect(url_for("student_detail", student_id=enrollment.student_id))
    return render_template("enrollment_form.html", students=students, groups=groups_list, student_id=student_id, group_id=group_id, today=date.today())


@app.route("/enrollments/<int:enrollment_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("students.manage")
def enrollment_edit(enrollment_id: int):
    enrollment = db.session.get(Enrollment, enrollment_id) or abort(404)
    students = Student.query.order_by(Student.full_name.asc()).all()
    groups_list = Group.query.order_by(Group.name.asc()).all()
    if request.method == "POST":
        student_id_value = int(request.form.get("student_id"))
        group = db.session.get(Group, int(request.form.get("group_id"))) or abort(404)
        duplicate = active_duplicate_enrollment(student_id_value, group.id, ignore_id=enrollment.id)
        if duplicate:
            flash("Cet étudiant est déjà inscrit dans ce groupe.", "error")
            return render_template("enrollment_form.html", enrollment=enrollment, students=students, groups=groups_list, student_id=enrollment.student_id, group_id=enrollment.group_id, today=date.today())
        price = decimal_value(request.form.get("price"))
        discount = decimal_value(request.form.get("discount"))
        enrollment.student_id = student_id_value
        enrollment.group_id = group.id
        enrollment.enrollment_date = parse_date(request.form.get("enrollment_date"), enrollment.enrollment_date)
        enrollment.price = price
        enrollment.discount = discount
        enrollment.final_price = price - discount
        enrollment.payment_status = request.form.get("payment_status", enrollment.payment_status)
        enrollment.status = request.form.get("status", enrollment.status)
        enrollment.note = request.form.get("note", "").strip()
        refresh_enrollment_status(enrollment)
        log_activity("update", "enrollments", enrollment.id, f"Inscription modifiée : {enrollment.enrollment_no}")
        db.session.commit()
        flash("Inscription modifiee.", "success")
        return redirect(url_for("student_detail", student_id=enrollment.student_id))
    return render_template("enrollment_form.html", enrollment=enrollment, students=students, groups=groups_list, student_id=enrollment.student_id, group_id=enrollment.group_id, today=date.today())


@app.route("/students/<int:student_id>/transfer", methods=["GET", "POST"])
@login_required
@permission_required("students.manage")
def student_transfer(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    active_enrollments = [item for item in student.active_enrollments if item.group]
    if not active_enrollments:
        flash("Aucune inscription active a transferer.", "warning")
        return redirect(url_for("student_detail", student_id=student.id))
    groups_list = Group.query.order_by(Group.name.asc()).all()
    if request.method == "POST":
        source_enrollment = db.session.get(Enrollment, int(request.form.get("source_enrollment_id"))) if request.form.get("source_enrollment_id") else None
        target_group = db.session.get(Group, int(request.form.get("target_group_id"))) if request.form.get("target_group_id") else None
        transfer_date = parse_date(request.form.get("transfer_date"), date.today())
        note = request.form.get("note", "").strip()
        if not source_enrollment or source_enrollment.student_id != student.id:
            flash("Inscription source introuvable.", "danger")
            return redirect(url_for("student_transfer", student_id=student.id))
        if not target_group:
            flash("Groupe cible introuvable.", "danger")
            return redirect(url_for("student_transfer", student_id=student.id))
        if source_enrollment.group_id == target_group.id:
            flash("Choisissez un autre groupe pour effectuer le transfert.", "warning")
            return redirect(url_for("student_transfer", student_id=student.id))
        existing_target = next((item for item in student.active_enrollments if item.group_id == target_group.id), None)
        if existing_target:
            flash("L'etudiant est deja inscrit dans ce groupe.", "warning")
            return redirect(url_for("student_transfer", student_id=student.id))
        source_group_name = source_enrollment.group.name if source_enrollment.group else "-"
        transfer_note = f"Transfere depuis {source_group_name} le {transfer_date.isoformat()}"
        if note:
            transfer_note += f" - {note}"
        source_enrollment.status = "archived"
        if source_enrollment.note:
            source_enrollment.note = f"{source_enrollment.note}\n{transfer_note}"
        else:
            source_enrollment.note = transfer_note
        new_price = decimal_value(request.form.get("price"), Decimal(target_group.course_price or 0))
        new_discount = decimal_value(request.form.get("discount"), source_enrollment.discount or Decimal("0"))
        new_enrollment = Enrollment(
            student_id=student.id,
            group_id=target_group.id,
            enrollment_date=transfer_date,
            price=new_price,
            discount=new_discount,
            final_price=new_price - new_discount,
            payment_status="unpaid",
            status="active",
            note=f"Transfert depuis {source_group_name}" + (f" - {note}" if note else ""),
        )
        db.session.add(new_enrollment)
        db.session.flush()
        refresh_enrollment_status(new_enrollment)
        log_activity("transfer", "students", student.id, f"Transfert etudiant : {student.full_name} de {source_group_name} vers {target_group.name}")
        db.session.commit()
        flash(f"Etudiant transfere vers {target_group.name}.", "success")
        return redirect(url_for("student_detail", student_id=student.id))
    return render_template("student_transfer.html", student=student, active_enrollments=active_enrollments, groups=groups_list, today=date.today())


@app.route("/schedules/<int:schedule_id>")
@login_required
@permission_required("schedules.view")
def schedule_detail(schedule_id: int):
    schedule = db.session.get(Schedule, schedule_id) or abort(404)
    group_access_or_404(schedule.group)
    selected_date = parse_date(request.args.get("date"), None)
    if not selected_date:
        today_value = date.today()
        selected_date = today_value if schedule_occurs_on(schedule, today_value) else next_schedule_occurrence(schedule, today_value)
    attendance_items = Attendance.query.filter_by(
        group_id=schedule.group_id,
        schedule_id=schedule.id,
        attendance_date=selected_date,
    ).order_by(Attendance.id.desc()).all()
    attendance_map = {item.student_id: item for item in attendance_items}
    return render_template(
        "schedule_detail.html",
        schedule=schedule,
        selected_date=selected_date,
        enrollments=schedule.group.active_enrollments,
        attendance_items=attendance_items,
        attendance_map=attendance_map,
    )


@app.route("/schedules/<int:schedule_id>/attendance/quick", methods=["POST"])
@login_required
@permission_required("attendance.manage")
def schedule_quick_attendance(schedule_id: int):
    schedule = db.session.get(Schedule, schedule_id) or abort(404)
    group_access_or_404(schedule.group)
    selected_date = parse_date(request.form.get("attendance_date"), date.today()) or date.today()
    student_id = request.form.get("student_id", type=int)
    status = (request.form.get("status") or "present").strip().lower()
    if status not in {"present", "absent"}:
        status = "present"
    student = db.session.get(Student, student_id) if student_id else None
    if not student:
        flash("Etudiant introuvable.", "error")
        return redirect(url_for("schedule_detail", schedule_id=schedule.id, date=selected_date.isoformat()))
    allowed_student_ids = {item.student_id for item in schedule.group.active_enrollments}
    if student.id not in allowed_student_ids:
        flash("Cet étudiant n'est pas inscrit dans ce groupe.", "error")
        return redirect(url_for("schedule_detail", schedule_id=schedule.id, date=selected_date.isoformat()))
    attendance_item = Attendance.query.filter_by(
        student_id=student.id,
        group_id=schedule.group_id,
        schedule_id=schedule.id,
        attendance_date=selected_date,
    ).first()
    if attendance_item:
        attendance_item.status = status
        attendance_item.marked_by = current_user().username
        attendance_item.observation = "Marqué depuis la fiche séance"
        log_activity("update", "attendance", attendance_item.id, f"Présence séance modifiée pour étudiant #{student.id}")
    else:
        attendance_item = Attendance(
            student_id=student.id,
            group_id=schedule.group_id,
            schedule_id=schedule.id,
            attendance_date=selected_date,
            status=status,
            observation="Marqué depuis la fiche séance",
            marked_by=current_user().username,
        )
        db.session.add(attendance_item)
        db.session.flush()
        log_activity("create", "attendance", attendance_item.id, f"Présence séance enregistrée pour étudiant #{student.id}")
    db.session.commit()
    flash(f"{student.full_name} marqué(e) {status}.", "success")
    return redirect(url_for("schedule_detail", schedule_id=schedule.id, date=selected_date.isoformat()))


@app.route("/schedules")
@login_required
@permission_required("schedules.view")
def schedules():
    selected_date = parse_date(request.args.get("date"), date.today())
    query = Schedule.query
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id:
        query = query.filter(Schedule.teacher_id == user.teacher_id)
    schedules_list = schedules_for_date(query, selected_date)
    return render_template("schedules_list.html", schedules=schedules_list, selected_date=selected_date)


@app.route("/schedules/new", methods=["GET", "POST"])
@login_required
@permission_required("schedules.manage")
def schedule_create():
    groups_list = Group.query.order_by(Group.name.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()
    if request.method == "POST":
        weekday_index = int(request.form.get("weekday_index", date.today().weekday()))
        lesson_date = next_date_for_weekday(weekday_index)
        start_time = parse_time(request.form.get("start_time"))
        end_time = parse_time(request.form.get("end_time"))
        teacher_id = int(request.form.get("teacher_id"))
        classroom_id = int(request.form.get("classroom_id"))
        error = schedule_conflict(lesson_date, start_time, end_time, teacher_id, classroom_id)
        if error:
            flash(error, "error")
        else:
            schedule = Schedule(
                group_id=int(request.form.get("group_id")),
                teacher_id=teacher_id,
                classroom_id=classroom_id,
                lesson_date=lesson_date,
                start_time=start_time,
                end_time=end_time,
                status=request.form.get("status", "planned"),
            )
            db.session.add(schedule)
            log_activity("create", "schedules", schedule.id, f"Séance ajoutée : {schedule.group.name if schedule.group else schedule.id}")
            db.session.commit()
            flash("Seance hebdomadaire ajoutee.", "success")
            return redirect(url_for("schedules", date=lesson_date.isoformat()))
    return render_template("schedule_form.html", schedule=None, groups=groups_list, teachers=teachers, classrooms=classrooms, today=date.today(), weekday_options=WEEKDAY_OPTIONS)


@app.route("/schedules/<int:schedule_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("schedules.manage")
def schedule_edit(schedule_id: int):
    schedule = db.session.get(Schedule, schedule_id) or abort(404)
    groups_list = Group.query.order_by(Group.name.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()
    if request.method == "POST":
        weekday_index = int(request.form.get("weekday_index", schedule.lesson_date.weekday()))
        lesson_date = next_date_for_weekday(weekday_index)
        start_time = parse_time(request.form.get("start_time"), schedule.start_time)
        end_time = parse_time(request.form.get("end_time"), schedule.end_time)
        teacher_id = int(request.form.get("teacher_id"))
        classroom_id = int(request.form.get("classroom_id"))
        error = schedule_conflict(lesson_date, start_time, end_time, teacher_id, classroom_id, ignore_id=schedule.id)
        if error:
            flash(error, "error")
        else:
            schedule.group_id = int(request.form.get("group_id"))
            schedule.teacher_id = teacher_id
            schedule.classroom_id = classroom_id
            schedule.lesson_date = lesson_date
            schedule.start_time = start_time
            schedule.end_time = end_time
            schedule.status = request.form.get("status", schedule.status)
            log_activity("update", "schedules", schedule.id, f"Séance modifiée : {schedule.group.name if schedule.group else schedule.id}")
            db.session.commit()
            flash("Seance hebdomadaire modifiee.", "success")
            return redirect(url_for("schedules", date=schedule.lesson_date.isoformat()))
    return render_template("schedule_form.html", schedule=schedule, groups=groups_list, teachers=teachers, classrooms=classrooms, today=date.today(), weekday_options=WEEKDAY_OPTIONS)


@app.route("/attendance")
@login_required
@permission_required("attendance.view")
def attendance():
    selected_date = parse_date(request.args.get("date"), date.today())
    date_from = parse_date(request.args.get("date_from"), selected_date)
    date_to = parse_date(request.args.get("date_to"), selected_date)
    group_id = request.args.get("group_id", type=int)
    student_id = request.args.get("student_id", type=int)
    status_filter = request.args.get("status", "all").strip()

    query = Attendance.query
    if date_from and date_to:
        query = query.filter(Attendance.attendance_date >= date_from, Attendance.attendance_date <= date_to)
    user = current_user()
    groups_query = filtered_status_query(Group.query, Group, "active")
    students_query = filtered_status_query(Student.query, Student, "active")
    if user.role.name == "teacher" and user.teacher_id:
        allowed_group_ids = teacher_group_ids(user)
        query = query.filter(Attendance.group_id.in_(allowed_group_ids))
        groups_query = groups_query.filter(Group.id.in_(allowed_group_ids))
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id.in_(allowed_group_ids)).distinct()
    if group_id:
        query = query.filter(Attendance.group_id == group_id)
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id == group_id).distinct()
    if student_id:
        query = query.filter(Attendance.student_id == student_id)
    if status_filter != "all":
        query = query.filter(Attendance.status == status_filter)

    items = query.order_by(Attendance.attendance_date.desc(), Attendance.id.desc()).all()
    return render_template(
        "attendance_list.html",
        items=items,
        selected_date=selected_date,
        date_from=date_from,
        date_to=date_to,
        group_id=group_id,
        student_id=student_id,
        status_filter=status_filter,
        groups_list=groups_query.order_by(Group.name.asc()).all(),
        students_list=students_query.order_by(Student.full_name.asc()).all(),
    )


@app.route("/attendance/new", methods=["GET", "POST"])
@login_required
@permission_required("attendance.manage")
def attendance_create():
    user = current_user()
    students_query = Student.query
    groups_query = Group.query
    schedules_query = Schedule.query.order_by(Schedule.lesson_date.desc())
    selected_group_id = request.args.get("group_id", type=int)
    selected_student_id = request.args.get("student_id", type=int)
    selected_schedule_id = request.args.get("schedule_id", type=int)

    if user.role.name == "teacher" and user.teacher_id:
        group_ids = teacher_group_ids(user)
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id.in_(group_ids)).distinct()
        groups_query = groups_query.filter(Group.id.in_(group_ids))
        schedules_query = schedules_query.filter(Schedule.group_id.in_(group_ids))

    if selected_group_id:
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id == selected_group_id).distinct()
        groups_query = groups_query.filter(Group.id == selected_group_id)
        schedules_query = schedules_query.filter(Schedule.group_id == selected_group_id)

    students_list = students_query.order_by(Student.full_name.asc()).all()
    groups_list = groups_query.order_by(Group.name.asc()).all()
    schedules_list = schedules_query.limit(50).all()

    if request.method == "POST":
        attendance_item = Attendance(
            student_id=int(request.form.get("student_id")),
            group_id=int(request.form.get("group_id")),
            schedule_id=int(request.form.get("schedule_id")) if request.form.get("schedule_id") else None,
            attendance_date=parse_date(request.form.get("attendance_date"), date.today()),
            status=request.form.get("status", "present"),
            justification=request.form.get("justification", "").strip(),
            observation=request.form.get("observation", "").strip(),
            marked_by=current_user().full_name,
        )
        db.session.add(attendance_item)
        log_activity("create", "attendance", attendance_item.id, f"Présence/absence enregistrée pour étudiant #{attendance_item.student_id}")
        db.session.commit()
        flash("Presence/absence enregistree.", "success")
        return redirect(url_for("attendance", date=attendance_item.attendance_date.isoformat()))
    return render_template("attendance_form.html", attendance_item=None, students=students_list, groups=groups_list, schedules=schedules_list, selected_group_id=selected_group_id, selected_student_id=selected_student_id, selected_schedule_id=selected_schedule_id)


@app.route("/attendance/<int:attendance_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("attendance.manage")
def attendance_edit(attendance_id: int):
    attendance_item = db.session.get(Attendance, attendance_id) or abort(404)
    user = current_user()
    if user.role.name == "teacher" and attendance_item.group.teacher_id != user.teacher_id:
        abort(403)
    students_list = Student.query.order_by(Student.full_name.asc()).all()
    groups_list = Group.query.order_by(Group.name.asc()).all()
    schedules_list = Schedule.query.order_by(Schedule.lesson_date.desc()).limit(50).all()
    if request.method == "POST":
        attendance_item.student_id = int(request.form.get("student_id"))
        attendance_item.group_id = int(request.form.get("group_id"))
        attendance_item.schedule_id = int(request.form.get("schedule_id")) if request.form.get("schedule_id") else None
        attendance_item.attendance_date = parse_date(request.form.get("attendance_date"), attendance_item.attendance_date)
        attendance_item.status = request.form.get("status", attendance_item.status)
        attendance_item.justification = request.form.get("justification", "").strip()
        attendance_item.observation = request.form.get("observation", "").strip()
        attendance_item.marked_by = current_user().full_name
        log_activity("update", "attendance", attendance_item.id, f"Présence/absence modifiée pour étudiant #{attendance_item.student_id}")
        db.session.commit()
        flash("Presence/absence modifiee.", "success")
        return redirect(url_for("attendance", date=attendance_item.attendance_date.isoformat()))
    return render_template("attendance_form.html", attendance_item=attendance_item, students=students_list, groups=groups_list, schedules=schedules_list)


@app.route("/payments")
@login_required
@permission_required("payments.view")
def payments():
    q = request.args.get("q", "").strip()
    month = request.args.get("month", type=int) or date.today().month
    year = request.args.get("year", type=int) or date.today().year
    group_id = request.args.get("group_id", type=int)
    student_id = request.args.get("student_id", type=int)
    payment_type = request.args.get("payment_type", "all").strip()
    date_from = parse_date(request.args.get("date_from"), None)
    date_to = parse_date(request.args.get("date_to"), None)

    query = Payment.query.join(Student).join(Group)
    user = current_user()
    groups_query = filtered_status_query(Group.query, Group, "active")
    students_query = filtered_status_query(Student.query, Student, "active")
    if user.role.name == "teacher" and user.teacher_id:
        allowed_group_ids = teacher_group_ids(user)
        query = query.filter(Payment.group_id.in_(allowed_group_ids))
        groups_query = groups_query.filter(Group.id.in_(allowed_group_ids))
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id.in_(allowed_group_ids)).distinct()
    if q:
        query = query.filter(
            or_(
                Student.full_name.ilike(f"%{q}%"),
                Payment.reference_no.ilike(f"%{q}%"),
                Group.name.ilike(f"%{q}%"),
            )
        )
    if group_id:
        query = query.filter(Payment.group_id == group_id)
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id == group_id).distinct()
    if student_id:
        query = query.filter(Payment.student_id == student_id)
    if payment_type != "all":
        query = query.filter(Payment.payment_type == payment_type)
    if date_from:
        query = query.filter(Payment.payment_date >= date_from)
    if date_to:
        query = query.filter(Payment.payment_date <= date_to)

    items = query.order_by(Payment.payment_date.desc(), Payment.id.desc()).all()
    due_rows = monthly_due_rows(month, year)
    if user.role.name == "teacher" and user.teacher_id:
        allowed = set(teacher_group_ids(user))
        due_rows = [row for row in due_rows if row["group"].id in allowed]
    if group_id:
        due_rows = [row for row in due_rows if row["group"].id == group_id]
    if student_id:
        due_rows = [row for row in due_rows if row["student"].id == student_id]
    months = [(i, f"{i:02d}") for i in range(1, 13)]
    years = list(range(date.today().year - 1, date.today().year + 3))
    unpaid_count = sum(1 for row in due_rows if row["is_unpaid"])
    partial_count = sum(1 for row in due_rows if row["is_partial"])
    payment_types = [("all", "Tous"), ("cash", "Especes"), ("card", "Carte"), ("transfer", "Virement"), ("cheque", "Cheque")]
    return render_template(
        "payments_list.html",
        items=items,
        q=q,
        month=month,
        year=year,
        months=months,
        years=years,
        due_rows=due_rows,
        unpaid_count=unpaid_count,
        partial_count=partial_count,
        group_id=group_id,
        student_id=student_id,
        payment_type=payment_type,
        date_from=date_from,
        date_to=date_to,
        groups_list=groups_query.order_by(Group.name.asc()).all(),
        students_list=students_query.order_by(Student.full_name.asc()).all(),
        payment_types=payment_types,
    )


@app.route("/payments/new", methods=["GET", "POST"])
@login_required
@permission_required("payments.manage")
def payment_create():
    student_id = request.args.get("student_id", type=int)
    group_id = request.args.get("group_id", type=int)
    selected_enrollment_id = request.args.get("enrollment_id", type=int)
    students_query = Student.query
    enrollments_query = Enrollment.query
    if group_id:
        enrollments_query = enrollments_query.filter(Enrollment.group_id == group_id)
        students_query = students_query.join(Enrollment).filter(Enrollment.group_id == group_id).distinct()
    students_list = students_query.order_by(Student.full_name.asc()).all()
    enrollments = enrollments_query.order_by(Enrollment.enrollment_date.desc()).all()
    if not selected_enrollment_id:
        for item in enrollments:
            if student_id and item.student_id != student_id:
                continue
            selected_enrollment_id = item.id
            break
    if request.method == "POST":
        enrollment = db.session.get(Enrollment, int(request.form.get("enrollment_id"))) if request.form.get("enrollment_id") else None
        group_id = enrollment.group_id if enrollment else int(request.form.get("group_id"))
        payment_date = parse_date(request.form.get("payment_date"), date.today())
        payment_month = int(request.form.get("payment_month") or payment_date.month)
        payment_year = int(request.form.get("payment_year") or payment_date.year)
        student_id_value = int(request.form.get("student_id"))
        # Plusieurs versements possibles pour chaque mensualite.
        # Le solde global d'inscription n'est pas le solde du mois choisi.
        if enrollment is None or enrollment.student_id != student_id_value:
            flash("Veuillez choisir une inscription correspondant à cet étudiant.", "error")
            return redirect(url_for("payment_create", student_id=student_id_value, group_id=group_id))
        amount = decimal_value(request.form.get("amount"))
        due = enrollment.monthly_amount
        already_paid = monthly_paid_amount(enrollment, payment_month, payment_year)
        remaining = due - already_paid
        if amount <= 0:
            flash("Le montant du paiement doit être supérieur à zéro.", "error")
            return redirect(url_for("payment_create", student_id=student_id_value, group_id=group_id, enrollment_id=enrollment.id))
        if remaining <= 0:
            flash(f"La mensualité {payment_month:02d}/{payment_year} est déjà entièrement réglée.", "error")
            return redirect(url_for("payment_create", student_id=student_id_value, group_id=group_id, enrollment_id=enrollment.id))
        if amount > remaining:
            flash(f"Le montant dépasse le reste à payer ({format_money(remaining)}).", "error")
            return redirect(url_for("payment_create", student_id=student_id_value, group_id=group_id, enrollment_id=enrollment.id))

        payment = Payment(
            student_id=student_id_value,
            group_id=group_id,
            enrollment_id=enrollment.id if enrollment else None,
            amount=amount,
            payment_date=payment_date,
            payment_month=payment_month,
            payment_year=payment_year,
            payment_type=request.form.get("payment_type", "cash"),
            reference_no=request.form.get("reference_no", "").strip(),
            note=request.form.get("note", "").strip(),
            received_by=current_user().full_name,
        )
        db.session.add(payment)
        db.session.flush()

        receipt = Receipt(
            receipt_no=generate_daily_sequence("RCT"),
            payment_id=payment.id,
            student_id=payment.student_id,
            issue_date=payment.payment_date,
            total_amount=payment.amount,
            created_by=current_user().full_name,
        )
        db.session.add(receipt)

        if enrollment:
            refresh_enrollment_status(enrollment)

        log_activity("payment", "payments", payment.id, f"Paiement enregistré pour étudiant #{payment.student_id} - {payment.amount}")
        db.session.commit()
        flash("Paiement enregistre et recu genere.", "success")
        return redirect(url_for("payment_receipt", payment_id=payment.id))
    months = [(i, f"{i:02d}") for i in range(1, 13)]
    years = list(range(date.today().year - 1, date.today().year + 3))
    return render_template("payment_form.html", payment=None, students=students_list, enrollments=enrollments, student_id=student_id, selected_group_id=group_id, selected_enrollment_id=selected_enrollment_id, months=months, years=years)


@app.route("/payments/<int:payment_id>/receipt")
@login_required
@permission_required("receipts.print")
def payment_receipt(payment_id: int):
    payment = db.session.get(Payment, payment_id) or abort(404)
    return render_template("receipt_print.html", payment=payment, receipt=payment.receipt)


@app.route("/certificates")
@login_required
@permission_required("certificates.manage")
def certificates():
    items = Certificate.query.order_by(Certificate.issue_date.desc(), Certificate.id.desc()).all()
    return render_template("certificates_list.html", items=items)


@app.route("/certificates/new", methods=["GET", "POST"])
@login_required
@permission_required("certificates.manage")
def certificate_create():
    students_list = Student.query.order_by(Student.full_name.asc()).all()
    groups_list = Group.query.order_by(Group.name.asc()).all()
    student_id = request.args.get("student_id", type=int)
    if request.method == "POST":
        student = db.session.get(Student, int(request.form.get("student_id"))) or abort(404)
        group = db.session.get(Group, int(request.form.get("group_id"))) or abort(404)
        certificate_type = request.form.get("certificate_type", "attestation_inscription")
        content = request.form.get("content", "").strip() or default_certificate_content(student, group, certificate_type)
        certificate = Certificate(
            certificate_no=generate_daily_sequence("ATT"),
            student_id=student.id,
            group_id=group.id,
            certificate_type=certificate_type,
            issue_date=parse_date(request.form.get("issue_date"), date.today()),
            content=content,
            created_by=current_user().full_name,
        )
        db.session.add(certificate)
        log_activity("create", "certificates", certificate.id, f"Attestation générée : {certificate.certificate_no}")
        db.session.commit()
        flash("Attestation generee.", "success")
        return redirect(url_for("certificate_print", certificate_id=certificate.id))
    return render_template("certificate_form.html", certificate=None, students=students_list, groups=groups_list, student_id=student_id)


@app.route("/certificates/<int:certificate_id>/print")
@login_required
@permission_required("certificates.manage")
def certificate_print(certificate_id: int):
    certificate = db.session.get(Certificate, certificate_id) or abort(404)
    return render_template("certificate_print.html", certificate=certificate)


@app.route("/users")
@login_required
@permission_required("users.manage")
def users():
    status_filter = request.args.get("status", "active")
    items = filtered_user_query(User.query, status_filter).order_by(User.full_name.asc()).all()
    return render_template("users_list.html", users=items, status_filter=status_filter)


@app.route("/users/new", methods=["GET", "POST"])
@login_required
@permission_required("users.manage")
def user_create():
    roles = Role.query.order_by(Role.label.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    selected_teacher_id = request.args.get("teacher_id", type=int)
    if request.method == "POST":
        user = User(
            full_name=request.form.get("full_name", "").strip(),
            username=request.form.get("username", "").strip(),
            email=request.form.get("email", "").strip() or None,
            phone=request.form.get("phone", "").strip(),
            role_id=int(request.form.get("role_id")),
            teacher_id=int(request.form.get("teacher_id")) if request.form.get("teacher_id") else None,
            is_active=True if request.form.get("is_active") == "1" else False,
        )
        user.set_password(request.form.get("password", "change123"))
        db.session.add(user)
        log_activity("create", "users", user.id, f"Utilisateur ajouté : {user.full_name}")
        db.session.commit()
        flash("Utilisateur ajoute.", "success")
        return redirect(url_for("users"))
    return render_template("user_form.html", user_item=None, roles=roles, teachers=teachers, selected_teacher_id=selected_teacher_id)


@app.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required("users.manage")
def user_edit(user_id: int):
    user_item = db.session.get(User, user_id) or abort(404)
    roles = Role.query.order_by(Role.label.asc()).all()
    teachers = Teacher.query.order_by(Teacher.full_name.asc()).all()
    if request.method == "POST":
        user_item.full_name = request.form.get("full_name", "").strip()
        user_item.username = request.form.get("username", "").strip()
        user_item.email = request.form.get("email", "").strip() or None
        user_item.phone = request.form.get("phone", "").strip()
        user_item.role_id = int(request.form.get("role_id"))
        user_item.teacher_id = int(request.form.get("teacher_id")) if request.form.get("teacher_id") else None
        user_item.is_active = True if request.form.get("is_active") == "1" else False
        if request.form.get("password"):
            user_item.set_password(request.form.get("password"))
        log_activity("update", "users", user_item.id, f"Utilisateur modifié : {user_item.full_name}")
        db.session.commit()
        flash("Utilisateur modifie.", "success")
        return redirect(url_for("users"))
    return render_template("user_form.html", user_item=user_item, roles=roles, teachers=teachers)


@app.route("/roles")
@login_required
@permission_required("roles.view")
def roles():
    return render_template("roles_list.html", roles=Role.query.order_by(Role.label.asc()).all())


@app.route("/database-backups")
@login_required
@permission_required("backups.manage")
def database_backups():
    db_path = database_file_path()
    db_exists = os.path.exists(db_path)
    db_info = {
        "path": db_path,
        "exists": db_exists,
        "size": os.path.getsize(db_path) if db_exists else 0,
        "modified_at": datetime.fromtimestamp(os.path.getmtime(db_path)) if db_exists else None,
    }
    return render_template("database_backups.html", backups=list_backups(), db_info=db_info)


@app.route("/database-backups/create", methods=["POST"])
@login_required
@permission_required("backups.manage")
def database_backups_create():
    backup_path = create_database_backup()
    log_activity("backup", "database", 0, f"Sauvegarde créée : {os.path.basename(backup_path)}")
    db.session.commit()
    flash("Sauvegarde créée avec succès.", "success")
    return redirect(url_for("database_backups"))


@app.route("/database-backups/current")
@login_required
@permission_required("backups.manage")
def database_backups_current_download():
    db_path = database_file_path()
    return send_file(db_path, as_attachment=True, download_name=os.path.basename(db_path))


@app.route("/database-backups/<backup_name>/download")
@login_required
@permission_required("backups.manage")
def database_backups_download(backup_name: str):
    backup_path = os.path.join(app.config["BACKUP_DIR"], backup_name)
    return send_file(backup_path, as_attachment=True, download_name=backup_name)


@app.route("/database-backups/<backup_name>/restore", methods=["POST"])
@login_required
@permission_required("backups.manage")
def database_backups_restore(backup_name: str):
    restore_database_backup(backup_name)
    log_activity("restore_backup", "database", 0, f"Restauration de la sauvegarde : {backup_name}")
    db.session.commit()
    flash("Sauvegarde restaurée.", "success")
    return redirect(url_for("database_backups"))


@app.route("/database-backups/<backup_name>/delete", methods=["POST"])
@login_required
@permission_required("backups.manage")
def database_backups_delete(backup_name: str):
    backup_path = os.path.join(app.config["BACKUP_DIR"], backup_name)
    if os.path.isfile(backup_path):
        os.remove(backup_path)
        log_activity("delete_backup", "database", 0, f"Suppression de la sauvegarde : {backup_name}")
        db.session.commit()
        flash("Sauvegarde supprimée.", "success")
    else:
        flash("Sauvegarde introuvable.", "error")
    return redirect(url_for("database_backups"))


@app.route("/activity-logs")
@login_required
@permission_required("activity.view")
def activity_logs():
    q = request.args.get("q", "").strip()
    action_filter = request.args.get("action", "all").strip()
    entity_filter = request.args.get("entity", "all").strip()
    query = ActivityLog.query
    if q:
        like = f"%{q}%"
        query = query.filter(or_(ActivityLog.user_name.ilike(like), ActivityLog.description.ilike(like)))
    if action_filter != "all":
        query = query.filter(ActivityLog.action == action_filter)
    if entity_filter != "all":
        query = query.filter(ActivityLog.entity_type == entity_filter)
    items = query.order_by(ActivityLog.created_at.desc()).limit(300).all()
    actions = [row[0] for row in db.session.query(ActivityLog.action).distinct().order_by(ActivityLog.action.asc()).all()]
    entities = [row[0] for row in db.session.query(ActivityLog.entity_type).distinct().order_by(ActivityLog.entity_type.asc()).all()]
    return render_template("activity_logs.html", items=items, q=q, action_filter=action_filter, entity_filter=entity_filter, actions=actions, entities=entities)


@app.route("/reports/today")
@login_required
@permission_required("reports.view")
def today_report():
    selected_date = parse_date(request.args.get("date"), date.today())
    query = Schedule.query
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id:
        query = query.filter_by(teacher_id=user.teacher_id)
    items = schedules_for_date(query, selected_date)
    occupied_rooms = sorted({item.classroom.name for item in items})
    return render_template("reports_today.html", items=items, selected_date=selected_date, occupied_rooms=occupied_rooms)



@app.route("/students/<int:student_id>/archive", methods=["POST"])
@login_required
@permission_required("students.manage")
def student_archive(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    archive_entity(student, "students", f"Archivage de l etudiant {student.full_name}")
    archive_student_related_enrollments(student)
    db.session.commit()
    flash("Etudiant archive de maniere securisee.", "success")
    return redirect(url_for("students", status="active"))


@app.route("/students/<int:student_id>/restore", methods=["POST"])
@login_required
@permission_required("students.manage")
def student_restore(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    restore_entity(student, "students", f"Restauration de l etudiant {student.full_name}")
    restore_student_auto_archived_enrollments(student)
    db.session.commit()
    flash("Etudiant restaure.", "success")
    return redirect(url_for("students", status="archived"))


@app.route("/teachers/<int:teacher_id>/archive", methods=["POST"])
@login_required
@permission_required("teachers.manage")
def teacher_archive(teacher_id: int):
    teacher = db.session.get(Teacher, teacher_id) or abort(404)
    archive_entity(teacher, "teachers", f"Archivage du professeur {teacher.full_name}")
    db.session.commit()
    flash("Professeur archive.", "success")
    return redirect(url_for("teachers", status="active"))


@app.route("/teachers/<int:teacher_id>/restore", methods=["POST"])
@login_required
@permission_required("teachers.manage")
def teacher_restore(teacher_id: int):
    teacher = db.session.get(Teacher, teacher_id) or abort(404)
    restore_entity(teacher, "teachers", f"Restauration du professeur {teacher.full_name}")
    db.session.commit()
    flash("Professeur restaure.", "success")
    return redirect(url_for("teachers", status="archived"))


@app.route("/subjects/<int:subject_id>/archive", methods=["POST"])
@login_required
@permission_required("subjects.manage")
def subject_archive(subject_id: int):
    subject = db.session.get(Subject, subject_id) or abort(404)
    archive_entity(subject, "subjects", f"Archivage de la matiere {subject.name}")
    db.session.commit()
    flash("Matiere archivee.", "success")
    return redirect(url_for("subjects", status="active"))


@app.route("/subjects/<int:subject_id>/restore", methods=["POST"])
@login_required
@permission_required("subjects.manage")
def subject_restore(subject_id: int):
    subject = db.session.get(Subject, subject_id) or abort(404)
    restore_entity(subject, "subjects", f"Restauration de la matiere {subject.name}")
    db.session.commit()
    flash("Matiere restauree.", "success")
    return redirect(url_for("subjects", status="archived"))


@app.route("/levels/<int:level_id>/archive", methods=["POST"])
@login_required
@permission_required("levels.manage")
def level_archive(level_id: int):
    level = db.session.get(Level, level_id) or abort(404)
    archive_entity(level, "levels", f"Archivage du niveau {level.name}")
    db.session.commit()
    flash("Niveau archive.", "success")
    return redirect(url_for("levels", status="active"))


@app.route("/levels/<int:level_id>/restore", methods=["POST"])
@login_required
@permission_required("levels.manage")
def level_restore(level_id: int):
    level = db.session.get(Level, level_id) or abort(404)
    restore_entity(level, "levels", f"Restauration du niveau {level.name}")
    db.session.commit()
    flash("Niveau restaure.", "success")
    return redirect(url_for("levels", status="archived"))


@app.route("/classrooms/<int:classroom_id>/archive", methods=["POST"])
@login_required
@permission_required("classrooms.manage")
def classroom_archive(classroom_id: int):
    classroom = db.session.get(Classroom, classroom_id) or abort(404)
    archive_entity(classroom, "classrooms", f"Archivage de la salle {classroom.name}")
    db.session.commit()
    flash("Salle archivee.", "success")
    return redirect(url_for("classrooms", status="active"))


@app.route("/classrooms/<int:classroom_id>/restore", methods=["POST"])
@login_required
@permission_required("classrooms.manage")
def classroom_restore(classroom_id: int):
    classroom = db.session.get(Classroom, classroom_id) or abort(404)
    restore_entity(classroom, "classrooms", f"Restauration de la salle {classroom.name}")
    db.session.commit()
    flash("Salle restauree.", "success")
    return redirect(url_for("classrooms", status="archived"))


@app.route("/groups/<int:group_id>/archive", methods=["POST"])
@login_required
@permission_required("groups.manage")
def group_archive(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    archive_entity(group, "groups", f"Archivage du groupe {group.name}")
    db.session.commit()
    flash("Groupe archive.", "success")
    return redirect(url_for("groups", status="active"))


@app.route("/groups/<int:group_id>/restore", methods=["POST"])
@login_required
@permission_required("groups.manage")
def group_restore(group_id: int):
    group = db.session.get(Group, group_id) or abort(404)
    restore_entity(group, "groups", f"Restauration du groupe {group.name}")
    db.session.commit()
    flash("Groupe restaure.", "success")
    return redirect(url_for("groups", status="archived"))


@app.route("/enrollments/<int:enrollment_id>/delete", methods=["POST"])
@login_required
@permission_required("students.manage")
def enrollment_delete(enrollment_id: int):
    enrollment = db.session.get(Enrollment, enrollment_id) or abort(404)
    student_id = enrollment.student_id
    group_name = enrollment.group.name if enrollment.group else "-"
    delete_enrollment_permanently(enrollment)
    log_activity("delete", "enrollments", enrollment_id, f"Suppression definitive de l inscription du groupe {group_name}")
    db.session.commit()
    flash("Inscription supprimée définitivement.", "success")
    return redirect(url_for("student_detail", student_id=student_id))


@app.route("/students/<int:student_id>/delete", methods=["POST"])
@login_required
@permission_required("students.manage")
def student_delete(student_id: int):
    student = db.session.get(Student, student_id) or abort(404)
    full_name = student.full_name
    delete_student_permanently(student)
    log_activity("delete", "students", student_id, f"Suppression definitive de l etudiant {full_name}")
    db.session.commit()
    flash("Etudiant supprimé définitivement.", "success")
    return redirect(url_for("students"))


@app.route("/users/<int:user_id>/deactivate", methods=["POST"])
@login_required
@permission_required("users.manage")
def user_deactivate(user_id: int):
    user_item = db.session.get(User, user_id) or abort(404)
    if user_item.id == current_user().id:
        flash("Vous ne pouvez pas desactiver votre propre compte.", "error")
        return redirect(url_for("users"))
    deactivate_user_item(user_item, f"Desactivation du compte {user_item.username}")
    db.session.commit()
    flash("Compte utilisateur desactive.", "success")
    return redirect(url_for("users", status="active"))


@app.route("/users/<int:user_id>/activate", methods=["POST"])
@login_required
@permission_required("users.manage")
def user_activate(user_id: int):
    user_item = db.session.get(User, user_id) or abort(404)
    activate_user_item(user_item, f"Activation du compte {user_item.username}")
    db.session.commit()
    flash("Compte utilisateur reactive.", "success")
    return redirect(url_for("users", status="inactive"))


@app.route("/payments/<int:payment_id>/receipt/pdf")
@login_required
@permission_required("receipts.print")
def payment_receipt_pdf(payment_id: int):
    payment = db.session.get(Payment, payment_id) or abort(404)
    return render_payment_receipt_pdf(payment)


@app.route("/certificates/<int:certificate_id>/pdf")
@login_required
@permission_required("certificates.manage")
def certificate_pdf(certificate_id: int):
    certificate = db.session.get(Certificate, certificate_id) or abort(404)
    return render_certificate_pdf(certificate)


@app.route("/reports/today/pdf")
@login_required
@permission_required("reports.view")
def today_report_pdf():
    selected_date = parse_date(request.args.get("date"), date.today())
    query = Schedule.query
    user = current_user()
    if user.role.name == "teacher" and user.teacher_id:
        query = query.filter_by(teacher_id=user.teacher_id)
    items = schedules_for_date(query, selected_date)
    occupied_rooms = sorted({item.classroom.name for item in items})
    return render_today_report_pdf(selected_date, items, occupied_rooms)


@app.route("/notifications")
@login_required
@permission_required("notifications.view")
def notifications():
    user = current_user()
    unpaid_items = []
    if user.has_permission("payments.view"):
        enrollments = [item for item in Enrollment.query.order_by(Enrollment.enrollment_date.desc()).all() if item.status != "archived" and item.remaining_balance > 0]
        if user.role.name == "teacher" and user.teacher_id:
            group_ids = set(teacher_group_ids(user))
            enrollments = [item for item in enrollments if item.group_id in group_ids]
        unpaid_items = enrollments[:20]

    absence_query = Attendance.query.filter(Attendance.attendance_date >= date.today() - timedelta(days=14), Attendance.status.in_(["absent", "late"]))
    if user.role.name == "teacher" and user.teacher_id:
        absence_query = absence_query.filter(Attendance.group_id.in_(teacher_group_ids(user)))
    absence_items = absence_query.order_by(Attendance.attendance_date.desc()).limit(20).all()
    history_items = NotificationLog.query.order_by(NotificationLog.created_at.desc()).limit(25).all()
    preview_url = session.pop("preview_url", None)
    preview_label = session.pop("preview_label", None)
    provider_hints = {
        "whatsapp": os.getenv("WHATSAPP_PROVIDER", "link"),
        "sms": os.getenv("SMS_PROVIDER", "simulated"),
    }
    return render_template(
        "notifications.html",
        unpaid_items=unpaid_items,
        absence_items=absence_items,
        history_items=history_items,
        preview_url=preview_url,
        preview_label=preview_label,
        provider_hints=provider_hints,
    )


@app.route("/notifications/send", methods=["POST"])
@login_required
@permission_required("notifications.manage")
def notification_send():
    channel = request.form.get("channel", "whatsapp")
    kind = request.form.get("kind", "manual")
    student = None
    enrollment = None
    attendance_item = None

    if kind == "payment_reminder":
        enrollment = db.session.get(Enrollment, int(request.form.get("enrollment_id"))) if request.form.get("enrollment_id") else None
        if not enrollment:
            flash("Inscription introuvable pour le rappel.", "error")
            return redirect(url_for("notifications"))
        student = enrollment.student
        message = payment_reminder_message(student, enrollment)
    elif kind == "absence_notice":
        attendance_item = db.session.get(Attendance, int(request.form.get("attendance_id"))) if request.form.get("attendance_id") else None
        if not attendance_item:
            flash("Absence introuvable pour le rappel.", "error")
            return redirect(url_for("notifications"))
        student = attendance_item.student
        message = absence_message(student, attendance_item)
    else:
        flash("Type de notification non supporte.", "error")
        return redirect(url_for("notifications"))

    phone = student.parent_phone or student.phone
    if not normalize_phone(phone):
        flash("Aucun numero de telephone exploitable pour cet etudiant.", "error")
        return redirect(url_for("notifications"))

    result = dispatch_notification(channel, phone, message)
    notification = NotificationLog(
        channel=channel,
        status=result.get("status", "preview"),
        provider=result.get("provider", ""),
        recipient_name=student.full_name,
        recipient_phone=phone,
        student_id=student.id,
        enrollment_id=enrollment.id if enrollment else None,
        attendance_id=attendance_item.id if attendance_item else None,
        context_type=kind,
        message=message,
        external_id=result.get("external_id", ""),
        created_by=current_user().full_name,
    )
    db.session.add(notification)
    log_activity("notification", "students", student.id, f"Notification {channel} {kind} pour {student.full_name}")
    db.session.commit()

    if result.get("preview_url"):
        session["preview_url"] = result["preview_url"]
        session["preview_label"] = f"Apercu {channel.upper()} pour {student.full_name}"
    if result.get("status") == "sent":
        flash(f"Notification {channel.upper()} envoyee.", "success")
    elif result.get("status") in {"preview", "simulated"}:
        flash(f"Notification {channel.upper()} preparee. Ouvre le lien d apercu pour finaliser.", "success")
    else:
        flash(result.get("detail", "Envoi impossible."), "error")
    return redirect(url_for("notifications"))


@app.route("/reports/statistics")
@login_required
@permission_required("reports.view")
def statistics_report():
    start_date, end_date = parse_range(30)
    stats = compute_statistics(start_date, end_date, current_user())
    return render_template("statistics.html", stats=stats)


@app.route("/reports/statistics/pdf")
@login_required
@permission_required("reports.view")
def statistics_report_pdf():
    start_date, end_date = parse_range(30)
    stats = compute_statistics(start_date, end_date, current_user())
    return render_statistics_pdf(stats)


@app.route("/reports/attendance")
@login_required
@permission_required("reports.view")
def attendance_report():
    selected_date = parse_date(request.args.get("date"), None)
    date_from = parse_date(request.args.get("date_from"), None)
    date_to = parse_date(request.args.get("date_to"), None)
    if selected_date:
        start_date = end_date = selected_date
    else:
        start_date = date_from or (date.today() - timedelta(days=30))
        end_date = date_to or date.today()
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    group_id = int(request.args.get("group_id")) if request.args.get("group_id") else None
    student_id = int(request.args.get("student_id")) if request.args.get("student_id") else None
    status_filter = (request.args.get("status") or "all").strip()
    report = build_attendance_report(start_date, end_date, current_user(), group_id=group_id, student_id=student_id, status_filter=status_filter)
    groups_list = filtered_status_query(Group.query, Group, "active").order_by(Group.name.asc()).all()
    students_list = filtered_status_query(Student.query, Student, "active").order_by(Student.full_name.asc()).all()
    return render_template("reports_attendance.html", report=report, selected_date=selected_date, date_from=start_date, date_to=end_date, groups_list=groups_list, students_list=students_list, group_id=group_id, student_id=student_id, status_filter=status_filter)


@app.route("/reports/attendance/pdf")
@login_required
@permission_required("reports.view")
def attendance_report_pdf():
    selected_date = parse_date(request.args.get("date"), None)
    date_from = parse_date(request.args.get("date_from"), None)
    date_to = parse_date(request.args.get("date_to"), None)
    if selected_date:
        start_date = end_date = selected_date
    else:
        start_date = date_from or (date.today() - timedelta(days=30))
        end_date = date_to or date.today()
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    group_id = int(request.args.get("group_id")) if request.args.get("group_id") else None
    student_id = int(request.args.get("student_id")) if request.args.get("student_id") else None
    status_filter = (request.args.get("status") or "all").strip()
    report = build_attendance_report(start_date, end_date, current_user(), group_id=group_id, student_id=student_id, status_filter=status_filter)
    filename = f"rapport_absences_{start_date.isoformat()}_{end_date.isoformat()}.pdf"
    return render_attendance_report_pdf(report, filename)


@app.route("/reports/unpaid")
@login_required
@permission_required("reports.view")
def unpaid_report():
    month_value = (request.args.get("month") or date.today().strftime("%Y-%m")).strip()
    overdue_only = request.args.get("scope") == "overdue"
    try:
        year, month = [int(part) for part in month_value.split("-", 1)]
    except Exception:
        year, month = date.today().year, date.today().month
        month_value = f"{year:04d}-{month:02d}"
    report = build_unpaid_report(month, year, current_user(), overdue_only=overdue_only)
    return render_template("reports_unpaid.html", report=report, month_value=month_value, scope=("overdue" if overdue_only else "all"))


@app.route("/reports/unpaid/pdf")
@login_required
@permission_required("reports.view")
def unpaid_report_pdf():
    month_value = (request.args.get("month") or date.today().strftime("%Y-%m")).strip()
    overdue_only = request.args.get("scope") == "overdue"
    try:
        year, month = [int(part) for part in month_value.split("-", 1)]
    except Exception:
        year, month = date.today().year, date.today().month
        month_value = f"{year:04d}-{month:02d}"
    report = build_unpaid_report(month, year, current_user(), overdue_only=overdue_only)
    filename = f"impayes_{year}_{month:02d}" + ("_retard" if overdue_only else "") + ".pdf"
    return render_unpaid_report_pdf(report, filename)


@app.route("/reports/cash/daily")
@login_required
@permission_required("reports.view")
def cash_daily_report():
    selected_date = parse_date(request.args.get("selected_date"), date.today()) or date.today()
    report = build_cash_report(selected_date, selected_date, current_user(), f"Jour du {selected_date.strftime('%d/%m/%Y')}")
    return render_template("cash_daily.html", report=report, selected_date=selected_date)


@app.route("/reports/cash/daily/pdf")
@login_required
@permission_required("reports.view")
def cash_daily_report_pdf():
    selected_date = parse_date(request.args.get("selected_date"), date.today()) or date.today()
    report = build_cash_report(selected_date, selected_date, current_user(), f"Jour du {selected_date.strftime('%d/%m/%Y')}")
    return render_cash_report_pdf(report, f"caisse_jour_{selected_date.isoformat()}.pdf", "Rapport caisse journalier")


@app.route("/reports/cash/monthly")
@login_required
@permission_required("reports.view")
def cash_monthly_report():
    month_value = (request.args.get("month") or date.today().strftime("%Y-%m")).strip()
    try:
        year, month = [int(part) for part in month_value.split("-", 1)]
    except Exception:
        year, month = date.today().year, date.today().month
        month_value = f"{year:04d}-{month:02d}"
    start_date, end_date = month_bounds(year, month)
    report = build_cash_report(start_date, end_date, current_user(), f"Mois {start_date.strftime('%m/%Y')}")
    return render_template("cash_monthly.html", report=report, month_value=month_value)


@app.route("/reports/cash/monthly/pdf")
@login_required
@permission_required("reports.view")
def cash_monthly_report_pdf():
    month_value = (request.args.get("month") or date.today().strftime("%Y-%m")).strip()
    try:
        year, month = [int(part) for part in month_value.split("-", 1)]
    except Exception:
        year, month = date.today().year, date.today().month
        month_value = f"{year:04d}-{month:02d}"
    start_date, end_date = month_bounds(year, month)
    report = build_cash_report(start_date, end_date, current_user(), f"Mois {start_date.strftime('%m/%Y')}")
    return render_cash_report_pdf(report, f"caisse_mois_{start_date.strftime('%Y_%m')}.pdf", "Rapport caisse mensuel")



def build_unpaid_report(month: int | None = None, year: int | None = None, user: User | None = None, overdue_only: bool = False):
    rows = monthly_due_rows(month, year)
    if user and user.role.name == "teacher" and user.teacher_id:
        allowed = set(teacher_group_ids(user))
        rows = [row for row in rows if row["group"] and row["group"].id in allowed]
    if overdue_only:
        rows = [row for row in rows if row["remaining"] > 0 and row["enrollment"].next_payment_date and row["enrollment"].next_payment_date < date.today()]
    else:
        rows = [row for row in rows if row["remaining"] > 0]
    totals = {
        "count": len(rows),
        "total_due": sum((row["due"] for row in rows), Decimal("0")) or Decimal("0"),
        "total_paid": sum((row["paid"] for row in rows), Decimal("0")) or Decimal("0"),
        "total_remaining": sum((row["remaining"] for row in rows), Decimal("0")) or Decimal("0"),
        "overdue_count": sum(1 for row in rows if row["enrollment"].next_payment_date and row["enrollment"].next_payment_date < date.today()),
        "partial_count": sum(1 for row in rows if row["is_partial"]),
        "unpaid_count": sum(1 for row in rows if row["is_unpaid"]),
    }
    by_group = defaultdict(lambda: {"count": 0, "remaining": Decimal("0")})
    for row in rows:
        name = row["group"].name if row["group"] else "-"
        by_group[name]["count"] += 1
        by_group[name]["remaining"] += row["remaining"]
    group_rows = [
        {"name": name, "count": values["count"], "remaining": values["remaining"]}
        for name, values in by_group.items()
    ]
    group_rows.sort(key=lambda row: (row["remaining"], row["count"], row["name"]), reverse=True)
    return {
        "month": month or date.today().month,
        "year": year or date.today().year,
        "rows": rows,
        "group_rows": group_rows,
        "totals": totals,
        "overdue_only": overdue_only,
        "period_label": f"{(month or date.today().month):02d}/{(year or date.today().year)}",
    }


def render_unpaid_report_pdf(report: dict, filename: str):
    def draw(pdf):
        title = "Rapport des impayés"
        subtitle = f"Période {report['period_label']}" + (" - En retard uniquement" if report['overdue_only'] else "")
        y = pdf_header(pdf, title, subtitle)
        pdf.setFont("Helvetica", 11)
        summary = [
            f"Échéances impayées : {report['totals']['count']}",
            f"Montant restant : {format_money(report['totals']['total_remaining'])}",
            f"En retard : {report['totals']['overdue_count']}",
        ]
        for line in summary:
            pdf.drawString(2 * cm, y, line)
            y -= 0.6 * cm
        y -= 0.15 * cm
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(2 * cm, y, "Élève")
        pdf.drawString(7.2 * cm, y, "Groupe")
        pdf.drawString(11.2 * cm, y, "Statut")
        pdf.drawString(13.5 * cm, y, "Échéance")
        pdf.drawRightString(19 * cm, y, "Reste")
        y -= 0.35 * cm
        pdf.line(2 * cm, y, 19 * cm, y)
        y -= 0.55 * cm
        pdf.setFont("Helvetica", 9)
        for row in report['rows']:
            y = ensure_pdf_page(pdf, y)
            student = row['student'].full_name if row['student'] else '-'
            group = row['group'].name if row['group'] else '-'
            due_date = row['enrollment'].next_payment_date.strftime('%d/%m/%Y') if row['enrollment'].next_payment_date else '-'
            status = 'Non payé' if row['is_unpaid'] else 'Partiel'
            if row['enrollment'].next_payment_date and row['enrollment'].next_payment_date < date.today():
                status = 'En retard'
            pdf.drawString(2 * cm, y, student[:28])
            pdf.drawString(7.2 * cm, y, group[:22])
            pdf.drawString(11.2 * cm, y, status[:14])
            pdf.drawString(13.5 * cm, y, due_date)
            pdf.drawRightString(19 * cm, y, format_money(row['remaining']))
            y -= 0.5 * cm
        if not report['rows']:
            pdf.drawString(2 * cm, y, 'Aucun impayé sur la période.')
    return pdf_response(filename, draw)


def seed_permissions_and_roles():
    for code, label in PERMISSION_DEFINITIONS:
        permission = Permission.query.filter_by(code=code).first()
        if not permission:
            db.session.add(Permission(code=code, label=label))
        else:
            permission.label = label
    db.session.commit()

    for name, label, description in [
        ("director", "Direction", "Acces complet au systeme"),
        ("secretary", "Secretaire", "Gestion administrative et financiere"),
        ("teacher", "Professeur", "Acces limite a ses groupes et absences"),
    ]:
        role = Role.query.filter_by(name=name).first()
        if not role:
            role = Role(name=name, label=label, description=description)
            db.session.add(role)
            db.session.flush()
        role.label = label
        role.description = description
        role.permissions = [Permission.query.filter_by(code=code).first() for code in ROLE_PERMISSIONS[name]]
    db.session.commit()


def seed_sample_data():
    if Subject.query.count() == 0:
        english = Subject(name="Anglais", description="Cours d anglais general", status="active")
        french = Subject(name="Francais", description="Cours de communication et grammaire", status="active")
        db.session.add_all([english, french])
        db.session.flush()

        a1 = Level(subject_id=english.id, name="A1", description="Debutant", order_no=1, status="active")
        b1 = Level(subject_id=english.id, name="B1", description="Intermediaire", order_no=2, status="active")
        fr_a1 = Level(subject_id=french.id, name="A1", description="Debutant", order_no=1, status="active")
        db.session.add_all([a1, b1, fr_a1])

        room1 = Classroom(name="Salle 1", capacity=18, location="Etage 1", status="active")
        room2 = Classroom(name="Salle 2", capacity=22, location="Etage 1", status="active")
        db.session.add_all([room1, room2])

        teacher1 = Teacher(
            teacher_code="PROF-0001",
            full_name="Sara Benali",
            phone="0600000001",
            email="sara@centre.test",
            specialization="Anglais",
            salary_type="hourly",
            salary_value=Decimal("120.00"),
            status="active",
        )
        teacher2 = Teacher(
            teacher_code="PROF-0002",
            full_name="Youssef Haddad",
            phone="0600000002",
            email="youssef@centre.test",
            specialization="Francais",
            salary_type="hourly",
            salary_value=Decimal("110.00"),
            status="active",
        )
        db.session.add_all([teacher1, teacher2])
        db.session.flush()

        group1 = Group(
            group_code="GRP-0001",
            name="Anglais Soir A1",
            subject_id=english.id,
            level_id=a1.id,
            teacher_id=teacher1.id,
            classroom_id=room1.id,
            max_students=20,
            course_price=Decimal("900.00"),
            start_date=date.today(),
            end_date=date.today(),
            status="active",
        )
        group2 = Group(
            group_code="GRP-0002",
            name="Francais Weekend A1",
            subject_id=french.id,
            level_id=fr_a1.id,
            teacher_id=teacher2.id,
            classroom_id=room2.id,
            max_students=16,
            course_price=Decimal("750.00"),
            start_date=date.today(),
            end_date=date.today(),
            status="active",
        )
        db.session.add_all([group1, group2])
        db.session.flush()

        student1 = Student(
            student_code="STU-0001",
            full_name="Amina Zahra",
            phone="0611111111",
            parent_phone="0622222222",
            email="amina@example.com",
            address="Casablanca",
            registration_date=date.today(),
            status="active",
        )
        student2 = Student(
            student_code="STU-0002",
            full_name="Omar Idrissi",
            phone="0633333333",
            email="omar@example.com",
            address="Rabat",
            registration_date=date.today(),
            status="active",
        )
        db.session.add_all([student1, student2])
        db.session.flush()

        enrollment1 = Enrollment(
            student_id=student1.id,
            group_id=group1.id,
            enrollment_date=date.today(),
            price=Decimal("900.00"),
            discount=Decimal("100.00"),
            final_price=Decimal("800.00"),
            payment_status="partial",
            status="active",
        )
        enrollment2 = Enrollment(
            student_id=student2.id,
            group_id=group2.id,
            enrollment_date=date.today(),
            price=Decimal("750.00"),
            discount=Decimal("0.00"),
            final_price=Decimal("750.00"),
            payment_status="unpaid",
            status="active",
        )
        db.session.add_all([enrollment1, enrollment2])
        db.session.flush()

        today_schedule1 = Schedule(
            group_id=group1.id,
            teacher_id=teacher1.id,
            classroom_id=room1.id,
            lesson_date=date.today(),
            start_time=time(18, 0),
            end_time=time(19, 30),
            status="planned",
        )
        today_schedule2 = Schedule(
            group_id=group2.id,
            teacher_id=teacher2.id,
            classroom_id=room2.id,
            lesson_date=date.today(),
            start_time=time(10, 0),
            end_time=time(11, 30),
            status="planned",
        )
        db.session.add_all([today_schedule1, today_schedule2])
        db.session.flush()

        payment = Payment(
            student_id=student1.id,
            group_id=group1.id,
            enrollment_id=enrollment1.id,
            amount=Decimal("400.00"),
            payment_date=date.today(),
            payment_type="cash",
            reference_no="INIT-001",
            note="Premier versement",
            received_by="Systeme",
        )
        db.session.add(payment)
        db.session.flush()

        receipt = Receipt(
            receipt_no=generate_daily_sequence("RCT"),
            payment_id=payment.id,
            student_id=student1.id,
            issue_date=date.today(),
            total_amount=Decimal("400.00"),
            created_by="Systeme",
        )
        db.session.add(receipt)

        certificate = Certificate(
            certificate_no=generate_daily_sequence("ATT"),
            student_id=student1.id,
            group_id=group1.id,
            certificate_type="attestation_inscription",
            issue_date=date.today(),
            content=default_certificate_content(student1, group1, "attestation_inscription"),
            created_by="Systeme",
        )
        db.session.add(certificate)

        absence = Attendance(
            student_id=student2.id,
            group_id=group2.id,
            schedule_id=today_schedule2.id,
            attendance_date=date.today(),
            status="absent",
            justification="",
            observation="Absence test",
            marked_by="Systeme",
        )
        db.session.add(absence)

        db.session.commit()

    if User.query.count() == 0:
        director_role = Role.query.filter_by(name="director").first()
        secretary_role = Role.query.filter_by(name="secretary").first()
        teacher_role = Role.query.filter_by(name="teacher").first()
        teacher = Teacher.query.filter_by(teacher_code="PROF-0001").first()

        admin = User(
            full_name="Admin Direction",
            username="admin",
            email="admin@centre.test",
            phone="0600001000",
            role_id=director_role.id,
            is_active=True,
        )
        admin.set_password("admin123")

        secretary = User(
            full_name="Secretaire Test",
            username="secretariat",
            email="secretariat@centre.test",
            phone="0600002000",
            role_id=secretary_role.id,
            is_active=True,
        )
        secretary.set_password("secret123")

        teacher_user = User(
            full_name="Sara Benali",
            username="prof",
            email="prof@centre.test",
            phone="0600003000",
            role_id=teacher_role.id,
            teacher_id=teacher.id if teacher else None,
            is_active=True,
        )
        teacher_user.set_password("prof123")

        db.session.add_all([admin, secretary, teacher_user])
        db.session.commit()


def ensure_column_exists(table_name: str, column_name: str, ddl: str):
    inspector = db.inspect(db.engine)
    existing = {column["name"] for column in inspector.get_columns(table_name)}
    if column_name in existing:
        return
    with db.engine.begin() as connection:
        connection.execute(db.text(f"ALTER TABLE {table_name} ADD COLUMN {ddl}"))


def first_subject_id() -> int | None:
    subject = Subject.query.order_by(Subject.name.asc(), Subject.id.asc()).first()
    return subject.id if subject else None


def merge_duplicate_levels() -> None:
    buckets: dict[str, list[Level]] = defaultdict(list)
    for level in Level.query.order_by(func.lower(Level.name), Level.order_no.asc(), Level.id.asc()).all():
        key = (level.name or '').strip().lower()
        if key:
            buckets[key].append(level)

    def status_rank(item: Level) -> tuple[int, int, int]:
        priority = {'active': 0, 'inactive': 1, 'archived': 2}.get((item.status or 'active').lower(), 3)
        return (priority, item.order_no or 9999, item.id or 9999)

    for siblings in buckets.values():
        if len(siblings) < 2:
            continue
        canonical = sorted(siblings, key=status_rank)[0]
        for duplicate in siblings:
            if duplicate.id == canonical.id:
                continue
            Group.query.filter_by(level_id=duplicate.id).update({Group.level_id: canonical.id}, synchronize_session=False)
            if not canonical.description and duplicate.description:
                canonical.description = duplicate.description
            if duplicate.order_no and (not canonical.order_no or duplicate.order_no < canonical.order_no):
                canonical.order_no = duplicate.order_no
            if canonical.status == 'archived' and duplicate.status != 'archived':
                canonical.status = duplicate.status
            db.session.delete(duplicate)


def migrate_existing_database():
    ensure_column_exists("teachers", "color", "color VARCHAR(20) DEFAULT ''")
    ensure_column_exists("groups", "color", "color VARCHAR(20) DEFAULT ''")

    teachers = Teacher.query.all()
    for teacher in teachers:
        if not teacher.color:
            teacher.color = default_color_for_index(teacher.id or 1)

    groups = Group.query.all()
    for group in groups:
        if not group.color:
            group.color = group.teacher.color if group.teacher and group.teacher.color else default_color_for_index(group.id or 1)

    merge_duplicate_levels()
    db.session.commit()


def initialize_database():
    db.create_all()
    migrate_existing_database()
    seed_permissions_and_roles()
    seed_sample_data()


with app.app_context():
    initialize_database()


@app.errorhandler(403)
def forbidden(_error):
    return render_template("error.html", code=403, message="Vous n avez pas la permission d acceder a cette page."), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="La page demandee est introuvable."), 404


if __name__ == "__main__":
    app.run(debug=True)
