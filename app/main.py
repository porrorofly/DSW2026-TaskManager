from datetime import datetime, timezone
from pathlib import Path as FilePath
from typing import Annotated
import uuid

from fastapi import FastAPI, File, HTTPException, Path, Query, UploadFile, status

from app.config import get_settings
from app.schemas import (
    AttachmentPublic,
    ProjectCreate,
    ProjectPublic,
    TaskCreate,
    TaskPriority,
    TaskPublic,
    TaskStatus,
    TaskUpdate,
)

# Se lee y valida .env / entorno UNA sola vez en memoria gracias a @lru_cache (Fail-Fast en arranque).
settings = get_settings()

# Metadatos del contrato OpenAPI (/docs, /redoc y /openapi.json) configurados desde Settings.
app = FastAPI(
    title=settings.app_name,
    description="Project and sequential task workflow management API with dependencies and PDF attachments.",
    version=settings.api_version,
    debug=settings.debug,
)

# --- DATOS INICIALES EN MEMORIA (Proyectos 1:N Tareas, y Dependencias entre Tareas) ---
# OJO: Todos los elementos deben incluir los campos exigidos por ProjectPublic / TaskPublic
# para evitar un 500 Internal Server Error (ResponseValidationError) al serializar la salida.
PROJECTS: list[dict] = [
    {
        "id": 1,
        "code": "PRJ-2026",
        "name": "Cloud Migration 2026",
        "description": "Core infrastructure migration to cloud environment.",
        "is_active": True,
        "created_at": datetime(2026, 2, 1, 9, 0, tzinfo=timezone.utc),
    },
    {
        "id": 2,
        "code": "APP-REDES",
        "name": "Mobile App Redesign",
        "description": "Cross-platform mobile client refresh.",
        "is_active": True,
        "created_at": datetime(2026, 2, 5, 10, 30, tzinfo=timezone.utc),
    },
]

TASKS: list[dict] = [
    {
        "id": 1,
        "title": "Architecture & Security Audit",
        "description": "Initial review of cloud infrastructure.",
        "status": TaskStatus.COMPLETED,
        "priority": TaskPriority.HIGH,
        "estimated_hours": 12,
        "project_id": 1,
        "is_start_node": True,
        "is_end_node": False,
        "depends_on": [],  # Tarea de inicio: no depende de ninguna otra
        "assignees": ["ana.dev", "carlos.sec"],
        "created_at": datetime(2026, 2, 10, 9, 0, tzinfo=timezone.utc),
        "attachments": [],
        "_internal_audit": "CONFIDENTIAL_COST_CENTER_A1",  # Ocultado automáticamente por TaskPublic (BOPLA)
    },
    {
        "id": 2,
        "title": "Database Schema Provisioning",
        "description": "Provision relational tables and indexes.",
        "status": TaskStatus.IN_PROGRESS,
        "priority": TaskPriority.HIGH,
        "estimated_hours": 8,
        "project_id": 1,
        "is_start_node": False,
        "is_end_node": False,
        "depends_on": [1],  # Requiere que la Tarea 1 esté completada
        "assignees": ["ana.dev"],
        "created_at": datetime(2026, 2, 11, 11, 0, tzinfo=timezone.utc),
        "attachments": [],
        "_internal_audit": "CONFIDENTIAL_COST_CENTER_A1",
    },
    {
        "id": 3,
        "title": "Final Production Deployment",
        "description": "Release workflow to production environment.",
        "status": TaskStatus.PENDING,
        "priority": TaskPriority.MEDIUM,
        "estimated_hours": 6,
        "project_id": 1,
        "is_start_node": False,
        "is_end_node": True,
        "depends_on": [1, 2],  # Tarea final: depende de las tareas 1 y 2
        "assignees": ["carlos.sec", "elena.ops"],
        "created_at": datetime(2026, 2, 12, 15, 0, tzinfo=timezone.utc),
        "attachments": [],
        "_internal_audit": "CONFIDENTIAL_COST_CENTER_A2",
    },
]

# Alias reutilizables con Annotated y Path para validar IDs positivos (> 0) sin repetir reglas.
# Si no cumple el tipo/rango (ej. /tasks/abc o /tasks/-3), FastAPI responde 422 automáticamente.
TaskIdPath = Annotated[
    int,
    Path(gt=0, title="Task ID", description="Unique positive integer identifier of the task"),
]
ProjectIdPath = Annotated[
    int,
    Path(gt=0, title="Project ID", description="Unique positive integer identifier of the project"),
]
AttachmentIdPath = Annotated[
    int,
    Path(gt=0, title="Attachment ID", description="Unique positive integer identifier of the attachment"),
]


def _get_task_or_404(task_id: int) -> dict:
    """Busca una tarea por ID; si supera la validación Path (> 0) pero no existe, devuelve 404 JSON."""
    task = next((t for t in TASKS if t["id"] == task_id), None)
    if not task:
        # En una API RESTful devolvemos HTTPException (JSON con {"detail": ...}), nunca HTML.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task with id {task_id} not found",
        )
    return task


# --- SISTEMA Y SALUD ---
@app.get("/health", tags=["System"])
async def health_check() -> dict:
    """Return service status and active environment configuration."""
    return {
        "status": "ok",
        "app_name": settings.app_name,
        "version": settings.api_version,
        "environment": settings.environment,
        "max_upload_size_mb": settings.max_upload_size_mb,
    }


# --- PROYECTOS (Ejercicio 1 Cap. 3.6 + Relación 1:N Cap. 2.1) ---
@app.post(
    "/projects",
    response_model=ProjectPublic,
    status_code=status.HTTP_201_CREATED,
    tags=["Projects"],
)
async def create_project(project_in: ProjectCreate) -> dict:
    """Create a new project (201 Created) or raise 409 Conflict if code already exists."""
    # 409 Conflict cuando el código de proyecto ya está registrado.
    if any(p.get("code") == project_in.code for p in PROJECTS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Project code already exists",
        )

    new_id = max((p["id"] for p in PROJECTS), default=0) + 1
    new_project = {
        **project_in.model_dump(),
        "id": new_id,
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
    }
    PROJECTS.append(new_project)
    return new_project


@app.get("/projects/{project_id}/tasks", response_model=list[TaskPublic], tags=["Projects"])
async def get_tasks_by_project(project_id: ProjectIdPath) -> list[dict]:
    """List all tasks belonging to a specific project ID."""
    # Primero verificamos si existe el proyecto padre para distinguir "no existe" (404) de "sin tareas" ([]).
    project_exists = any(p["id"] == project_id for p in PROJECTS)
    if not project_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project with id {project_id} not found",
        )
    return [task for task in TASKS if task["project_id"] == project_id]


# --- TAREAS ---
# ¡OJO! FastAPI evalúa las rutas de arriba abajo: las rutas estáticas fijas (/tasks/start-nodes)
# SIEMPRE deben ir antes que las dinámicas (/tasks/{task_id}), o "start-nodes" fallaría con 422 al intentar pasarlo a int.
@app.get("/tasks/start-nodes", response_model=list[TaskPublic], tags=["Tasks"])
async def get_start_node_tasks() -> list[dict]:
    """Retrieve all initial tasks (start nodes) that have no prior dependencies."""
    return [task for task in TASKS if task["is_start_node"]]


@app.get("/tasks", response_model=list[TaskPublic], tags=["Tasks"])
async def get_tasks(
    # Parámetros opcionales de consulta (Query): StrEnum genera desplegables cerrados en Swagger UI (/docs).
    task_status: Annotated[TaskStatus | None, Query(alias="status")] = None,
    priority: TaskPriority | None = None,
    project_id: int | None = None,
    # Ejercicio 2 (Cap. 2.5): filtrado opcional por usuario asignado.
    assignee: Annotated[
        str | None,
        Query(
            min_length=3,
            max_length=30,
            description="Filter tasks assigned to a specific username",
        ),
    ] = None,
    search: Annotated[
        str | None,
        Query(max_length=50, description="Case-insensitive search by task title"),
    ] = None,
    # Paginación segura (skip / limit) para evitar devolver colecciones masivas de golpe.
    skip: Annotated[int, Query(ge=0, description="Number of tasks to skip (offset)")] = 0,
    limit: Annotated[
        int, Query(ge=1, le=100, description="Maximum number of tasks to return")
    ] = 20,
) -> list[dict]:
    """Retrieve task collection with optional filtering and pagination."""
    filtered_tasks = TASKS

    if task_status:
        filtered_tasks = [t for t in filtered_tasks if t["status"] == task_status]
    if priority:
        filtered_tasks = [t for t in filtered_tasks if t["priority"] == priority]
    if project_id is not None:
        filtered_tasks = [t for t in filtered_tasks if t["project_id"] == project_id]
    if assignee:
        normalized_assignee = assignee.strip().lower()
        filtered_tasks = [
            t
            for t in filtered_tasks
            if normalized_assignee in [u.lower() for u in t.get("assignees", [])]
        ]
    if search:
        search_lower = search.lower()
        filtered_tasks = [t for t in filtered_tasks if search_lower in t["title"].lower()]

    return filtered_tasks[skip : skip + limit]


@app.get("/tasks/{task_id}", response_model=TaskPublic, tags=["Tasks"])
async def get_task_by_id(task_id: TaskIdPath) -> dict:
    """Retrieve a single task by its unique ID. Raises 404 if not found."""
    return _get_task_or_404(task_id)


@app.get("/tasks/{task_id}/dependencies", response_model=list[TaskPublic], tags=["Tasks"])
async def get_task_dependencies(task_id: TaskIdPath) -> list[dict]:
    """Retrieve full task objects for all predecessor tasks listed in depends_on."""
    # Ejercicio 1 (Cap. 2.5): 404 si no existe, 400 si es nodo inicial, o lista de predecesoras.
    task = _get_task_or_404(task_id)

    if task["is_start_node"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start node tasks do not have prior dependencies",
        )

    dependency_ids = task.get("depends_on", [])
    return [t for t in TASKS if t["id"] in dependency_ids]


@app.get("/tasks/{task_id}/readiness", tags=["Tasks"])
async def get_task_readiness(task_id: TaskIdPath) -> dict:
    """Check whether all predecessor tasks are completed so this task can start."""
    # Ejercicio 3 / Reto (Cap. 2.5): una tarea puede empezar solo si todas sus dependencias están COMPLETED.
    task = _get_task_or_404(task_id)
    dependency_ids = task.get("depends_on", [])

    tasks_by_id = {t["id"]: t for t in TASKS}
    blocking_task_ids = [
        dep_id
        for dep_id in dependency_ids
        if dep_id not in tasks_by_id or tasks_by_id[dep_id]["status"] != TaskStatus.COMPLETED
    ]

    return {
        "task_id": task["id"],
        "title": task["title"],
        "can_start": len(blocking_task_ids) == 0,
        "blocking_task_ids": blocking_task_ids,
    }


@app.post(
    "/tasks",
    response_model=TaskPublic,
    status_code=status.HTTP_201_CREATED,
    tags=["Tasks"],
)
async def create_task(task_in: TaskCreate) -> dict:
    """Create a new task in pending status and assign a server-generated ID."""
    # Prevención BOPLA (Mass Assignment): TaskCreate no acepta id ni status del cliente;
    # el servidor los asigna y response_model=TaskPublic filtra campos privados como _internal_audit.
    new_id = max((t["id"] for t in TASKS), default=0) + 1
    new_task = {
        **task_in.model_dump(),
        "id": new_id,
        "status": TaskStatus.PENDING,
        "created_at": datetime.now(timezone.utc),
        "attachments": [],
        "_internal_audit": "CONFIDENTIAL_AUTO",
    }
    TASKS.append(new_task)
    return new_task


@app.patch("/tasks/{task_id}", response_model=TaskPublic, tags=["Tasks"])
async def update_task(task_id: TaskIdPath, task_in: TaskUpdate) -> dict:
    """Partially update an existing task using exclude_unset=True."""
    task = _get_task_or_404(task_id)
    # exclude_unset=True extrae ÚNICAMENTE los campos enviados de forma explícita en el JSON del PATCH,
    # evitando sobrescribir con None el resto de atributos de la tarea.
    update_data = task_in.model_dump(exclude_unset=True)
    task.update(update_data)
    return task


@app.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Tasks"],
)
async def delete_task(task_id: TaskIdPath) -> None:
    """Delete a task by ID if no other tasks depend on it. Returns 204 No Content."""
    _get_task_or_404(task_id)

    # Ejercicio 2 (Cap. 3.6): proteger la integridad del grafo devolviendo 409 Conflict
    # si otras tareas tienen este task_id dentro de depends_on.
    dependent_ids = [t["id"] for t in TASKS if task_id in t.get("depends_on", [])]
    if dependent_ids:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete task {task_id} because tasks {dependent_ids} depend on it",
        )

    for index, task in enumerate(TASKS):
        if task["id"] == task_id:
            TASKS.pop(index)
            return None  # 204 No Content: no devuelve cuerpo JSON.


# --- ADJUNTOS PDF (Subida segura Cap. 3.4 + Listado y borrado físico Ejercicio 3 Cap. 3.6) ---
@app.post(
    "/tasks/{task_id}/attachments",
    response_model=AttachmentPublic,
    status_code=status.HTTP_201_CREATED,
    tags=["Attachments"],
)
async def upload_task_attachment(
    task_id: TaskIdPath,
    file: Annotated[
        UploadFile,
        File(description="PDF document (technical spec or evidence)"),
    ],
) -> dict:
    """Attach a validated PDF file to an existing task using 4 security barriers."""
    target_task = _get_task_or_404(task_id)

    # 1ª Barrera: validar tipo MIME y extensión .pdf (415 Unsupported Media Type).
    safe_original_name = FilePath(file.filename or "document.pdf").name
    if file.content_type != "application/pdf" or not safe_original_name.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only valid PDF files (application/pdf) are allowed",
        )

    # Lectura asíncrona no bloqueante para el Event Loop de Uvicorn.
    content = await file.read()
    file_size = len(content)

    # 2ª Barrera: rechazar vacíos (400) y limitar tamaño según configuración tipada (413).
    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded PDF file cannot be empty",
        )

    if file_size > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the maximum allowed size of {settings.max_upload_size_mb} MB",
        )

    # 3ª Barrera: comprobar Magic Bytes (%PDF-) para detectar archivos falsificados/renombrados.
    if not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid PDF file signature (corrupted or spoofed file)",
        )

    # 4ª Barrera: renombrar con UUID4 en settings.upload_dir para evitar Path Traversal y colisiones.
    stored_filename = f"task_{task_id}_{uuid.uuid4().hex}.pdf"
    destination_path = settings.upload_dir / stored_filename
    destination_path.write_bytes(content)

    attachment_id = max((a["id"] for a in target_task["attachments"]), default=0) + 1
    attachment_record = {
        "id": attachment_id,
        "task_id": task_id,
        "original_filename": safe_original_name,
        "stored_filename": stored_filename,
        "content_type": file.content_type,
        "file_size_bytes": file_size,
        "uploaded_at": datetime.now(timezone.utc),
    }
    target_task["attachments"].append(attachment_record)
    return attachment_record


@app.get(
    "/tasks/{task_id}/attachments",
    response_model=list[AttachmentPublic],
    tags=["Attachments"],
)
async def list_task_attachments(task_id: TaskIdPath) -> list[dict]:
    """List all PDF attachments belonging to a specific task."""
    target_task = _get_task_or_404(task_id)
    return target_task.get("attachments", [])


@app.delete(
    "/tasks/{task_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Attachments"],
)
async def delete_task_attachment(
    task_id: TaskIdPath,
    attachment_id: AttachmentIdPath,
) -> None:
    """Delete a PDF attachment metadata record and remove its physical file from disk."""
    target_task = _get_task_or_404(task_id)
    attachments = target_task.get("attachments", [])

    for index, attachment in enumerate(attachments):
        if attachment["id"] == attachment_id:
            removed = attachments.pop(index)
            # Borrado físico seguro del archivo en disco usando settings.upload_dir.
            file_to_remove = settings.upload_dir / removed["stored_filename"]
            file_to_remove.unlink(missing_ok=True)
            return None

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Attachment with id {attachment_id} not found for task {task_id}",
    )