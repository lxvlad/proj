from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session
from database import engine, Base, get_db
import models
import numpy as np
import os
import time
from passlib.context import CryptContext
from pydantic import BaseModel
from typing import Optional

# Ініціалізація таблиць в БД
Base.metadata.create_all(bind=engine)

app = FastAPI()

# Налаштування хешування паролів
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Отримуємо ID сервера з змінних середовища (для перевірки Load Balancer)
INSTANCE_ID = os.getenv("INSTANCE_ID", "Unknown Server")

# --- Pydantic Схеми (Validation) ---

class MatrixInput(BaseModel):
    size: int  # Клієнт надсилає тільки розмір (N x N)

class UserLogin(BaseModel):
    username: str
    password: str

# --- API Endpoints ---

@app.get("/")
def root():
    """Перевірка статусу сервера та його ID"""
    return {"message": f"Hello from {INSTANCE_ID}", "status": "ok"}

@app.post("/register")
def register(user: UserLogin, db: Session = Depends(get_db)):
    """Реєстрація нового користувача"""
    # Хешуємо пароль
    hashed_pw = pwd_context.hash(user.password)
    db_user = models.User(username=user.username, hashed_password=hashed_pw)
    try:
        db.add(db_user)
        db.commit()
        db.refresh(db_user)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=400, detail="Username already exists")
    
    return {"status": "created", "user_id": db_user.id}

@app.post("/login")
def login(user: UserLogin, db: Session = Depends(get_db)):
    """Вхід користувача"""
    db_user = db.query(models.User).filter(models.User.username == user.username).first()
    
    if not db_user or not pwd_context.verify(user.password, db_user.hashed_password):
        raise HTTPException(status_code=401, detail="Bad credentials")
    
    # У навчальних цілях повертаємо ID як токен
    return {"token": str(db_user.id), "username": db_user.username}

@app.post("/tasks")
def create_task(data: MatrixInput, user_id: int, db: Session = Depends(get_db)):
    """
    Створення трудомісткої задачі.
    1. Генерує дві матриці розміром size x size.
    2. Множить їх (навантажує CPU).
    3. Зберігає результат.
    """
    # 1. Валідація вхідних даних
    if data.size > 3000:
        raise HTTPException(status_code=400, detail="Size too large. Max allowed is 3000.")
    if data.size < 2:
        raise HTTPException(status_code=400, detail="Size must be at least 2.")

    # 2. Створення запису в БД (статус PROCESSING)
    description = f"Random Matrix {data.size}x{data.size}"
    task = models.Task(
        user_id=user_id,
        matrix_a=description, # Зберігаємо опис, а не самі дані
        matrix_b=description,
        status="PROCESSING",
        processed_by=INSTANCE_ID
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    try:
        # 3. Виконання важких обчислень
        
        # Генерація (витрачає RAM)
        mat_a = np.random.rand(data.size, data.size)
        mat_b = np.random.rand(data.size, data.size)

        # Перевірка, чи користувач не скасував задачу, поки ми генерували
        db.refresh(task)
        if task.status == "CANCELLED":
            return {"status": "Task was cancelled during generation"}

        # Множення (витрачає CPU) - ОСНОВНЕ НАВАНТАЖЕННЯ
        start_time = time.time()
        res_matrix = np.dot(mat_a, mat_b)
        end_time = time.time()
        
        duration = end_time - start_time

        # 4. Завершення
        # Ми не записуємо результат (res_matrix) в БД, бо він може займати гігабайти.
        # Записуємо статистику.
        task.result = {
            "message": "Calculation success",
            "duration_seconds": round(duration, 4),
            "matrix_shape": f"{data.size}x{data.size}",
            "operations_approx": 2 * (data.size ** 3) # Оцінка складності O(N^3)
        }
        task.status = "COMPLETED"
        db.commit()

    except Exception as e:
        task.status = "ERROR"
        task.result = {"error": str(e)}
        db.commit()
        # Логуємо помилку в консоль контейнера
        print(f"Error processing task {task.id}: {e}")
        # Повертаємо ID, навіть якщо помилка, щоб фронтенд міг показати статус ERROR
    
    return {"task_id": task.id, "server": INSTANCE_ID}

@app.get("/tasks")
def get_history(user_id: int, db: Session = Depends(get_db)):
    """Отримання історії задач користувача"""
    tasks = db.query(models.Task)\
        .filter(models.Task.user_id == user_id)\
        .order_by(models.Task.created_at.desc())\
        .all()
    return tasks

@app.put("/tasks/{task_id}/cancel")
def cancel_task(task_id: int, user_id: int, db: Session = Depends(get_db)):
    """Скасування задачі"""
    task = db.query(models.Task).filter(models.Task.id == task_id, models.Task.user_id == user_id).first()
    
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    if task.status in ["COMPLETED", "ERROR"]:
        return {"message": "Task already finished"}
    
    task.status = "CANCELLED"
    db.commit()
    return {"message": "Task cancelled"}