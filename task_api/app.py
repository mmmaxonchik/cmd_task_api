import asyncio
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from enum import Enum
from ipaddress import IPv4Address
from typing import List, Optional, Dict, Self

import redis.asyncio as redis
import requests
import websockets
from fastapi import HTTPException, WebSocket, FastAPI
from pydantic import BaseModel, model_validator, PositiveInt
from websockets import ConnectionClosedOK


def get_required_env_var(name: str) -> str:
    value = os.getenv(name)
    if value is None:
        raise ValueError(f"Environment variable {name} is not set")
    return value


WEBSSH_IPv4 = get_required_env_var("WEBSSH_IPv4")
WEBSSH_PORT = int(get_required_env_var("WEBSSH_PORT"))
WEBSSH_SOCKET = f"{WEBSSH_IPv4}:{WEBSSH_PORT}"
REDIS_IPv4 = get_required_env_var("REDIS_IPv4")
REDIS_PORT = int(get_required_env_var("REDIS_PORT"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await redis_client.close()


app = FastAPI(lifespan=lifespan)
redis_client = redis.Redis(host=REDIS_IPv4, port=REDIS_PORT, db=0, decode_responses=True)


class Connection(BaseModel):
    port: int
    ipv4: IPv4Address
    username: str
    password: Optional[str] = None
    ssh_key: Optional[str] = None
    ssh_key_pass_phrase: Optional[str] = None
    command_after_login: Optional[str] = None
    regex_for_status: str = r'!\[(.*?):(\d+):([^\]]*)\]!'

    @model_validator(mode='after')
    def check_passwords_match(self) -> Self:
        if self.password is None and self.ssh_key is None:
            raise ValueError("Required password or ssh_key.")
        return self

    def model_dump(self, **kwargs) -> dict:
        data = super().model_dump(**kwargs)
        data['ipv4'] = str(data['ipv4'])
        return data


class TaskType(str, Enum):
    input = "input"
    state = "state"


class Task(BaseModel):
    task_type: TaskType
    answer: str
    regex: str
    payload: Optional[str] = ""
    is_complete: bool = False

    @model_validator(mode='after')
    def check_task_type(self) -> Self:
        if self.task_type == TaskType.state and not len(self.payload):
            raise ValueError("Required payload for executing command.")
        return self


class LabRequest(BaseModel):
    connections: List[Connection]
    users: List[str]
    tasks: List[Task]
    expiration_seconds: PositiveInt

    @model_validator(mode='after')
    def check_equal_num(self) -> Self:
        if len(self.users) != len(self.connections):
            raise ValueError("Number of users and connections must be equal.")
        if len(set(self.users)) != len(self.users):
            raise ValueError("Usernames in 'users' field must be unique.")
        connection_ports = list(map(lambda el: el.port, self.connections))
        if len(set(connection_ports)) != len(connection_ports):
            raise ValueError("Ports in 'connections' field must be unique.")
        return self


class LabResponse(BaseModel):
    lab_id: str
    session_ids: List[Dict[str, str]]


class LabMeta(BaseModel):
    lab_id: str
    details: "LabDetails"


class LabDetails(BaseModel):
    connections: List[Connection]
    users: List[str]
    tasks: List[Task]
    expiration_seconds: PositiveInt


class LabsResponse(BaseModel):
    labs: List[LabResponse]


class UserSession(BaseModel):
    id: uuid.UUID
    username: str
    connection: Connection
    tasks: List[Task]


def get_ws_client_token(connection: Connection) -> str | None:
    headers = {
        'Accept': '*/*',
        'Accept-Language': 'en-US,en;q=0.9,ru;q=0.8',
        'Connection': 'keep-alive',
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
    }

    params = {
        'hostname': f'{connection.ipv4}',
        'username': f'{connection.username}',
        'password': f'{connection.password}',
        'port': f'{connection.port}'}

    response = requests.post(f"http://{WEBSSH_SOCKET}", params=params, headers=headers)
    if response.status_code == 200:
        return response.json().get("id", None)
    return None


@app.post("/labs", response_model=LabResponse)
async def create_lab(lab_request: LabRequest):
    lab_id = str(uuid.uuid4())
    session_ids = []

    for index, user in enumerate(lab_request.users):
        session_id = str(uuid.uuid4())

        session_data_json = UserSession(
            id=uuid.UUID(session_id),
            username=user,
            connection=lab_request.connections[index],
            tasks=lab_request.tasks
        ).model_dump_json()

        session_ids.append({"username": user, "session_id": session_id})

        await redis_client.setex(
            f"lab:{lab_id}:session:{session_id}",
            lab_request.expiration_seconds,
            session_data_json
        )

    await redis_client.setex(
        f"lab:{lab_id}",
        lab_request.expiration_seconds,
        lab_request.model_dump_json()
    )
    return LabResponse(lab_id=lab_id, session_ids=session_ids)


@app.get("/labs", response_model=LabsResponse)
async def get_all_labs() -> LabsResponse:
    lab_ids = await redis_client.keys("lab:" + "?" * 36)
    lab_ids = set(map(lambda el: el.split(":")[1], lab_ids))
    labs = []
    for lab_id in lab_ids:
        session_keys = await redis_client.keys(f"lab:{lab_id}:session:" + "?" * 36)
        session_ids = []
        for key in session_keys:
            session_data = UserSession.model_validate_json(await redis_client.get(key))
            session_ids.append({"username": session_data.username, "session_id": str(session_data.id)})
        labs.append(LabResponse(session_ids=session_ids, lab_id=lab_id))
    return LabsResponse(labs=labs)


@app.get("/labs/{lab_id}", response_model=LabResponse)
async def get_lab(lab_id: uuid.UUID) -> LabResponse:
    if not await redis_client.exists(f"lab:{lab_id}"):
        raise HTTPException(status_code=404, detail="Lab not found")

    session_keys = await redis_client.keys(f"lab:{lab_id}:session:" + "?" * 36)
    session_ids = []
    for key in session_keys:
        session_data = UserSession.model_validate_json(await redis_client.get(key))
        session_ids.append({"username": session_data.username, "session_id": str(session_data.id)})

    return LabResponse(lab_id=str(lab_id), session_ids=session_ids)


@app.get("/labs/{lab_id}/meta", response_model=LabMeta)
async def get_lab_detail(lab_id: uuid.UUID) -> LabMeta:
    if not await redis_client.exists(f"lab:{lab_id}"):
        raise HTTPException(status_code=404, detail="Lab not found.")

    json_data = await redis_client.get(f"lab:{lab_id}")
    return LabMeta(lab_id=str(lab_id), details=LabDetails.model_validate_json(json_data))


@app.delete("/labs/{lab_id}")
async def delete_lab(lab_id: uuid.UUID):
    if not await redis_client.exists(f"lab:{lab_id}"):
        raise HTTPException(status_code=404, detail="Lab not found")

    session_keys = await redis_client.keys(f"lab:{lab_id}:session:" + "?" * 36)
    await redis_client.delete(f"lab:{lab_id}")
    for key in session_keys:
        await redis_client.delete(key)

    return {"message": "Lab deleted successfully"}


async def get_last_incomplete_task(user_data: UserSession) -> Optional[Task]:
    for task in user_data.tasks:
        if not task.is_complete:
            return task
    return None


async def complete_last_incomplete_task(user_data: UserSession) -> bool:
    for task in user_data.tasks:
        if not task.is_complete:
            task.is_complete = True
            return True
    return False


def match_commands(data: bytes, regex_for_status: str) -> List[str]:
    decoded_data = data.decode('utf-8', errors='ignore')
    return [match[0] for match in re.findall(regex_for_status, decoded_data)]


async def forward(ws_a: WebSocket, ws_b, close_event: asyncio.Event):
    try:
        while True:
            if close_event.is_set():
                await ws_a.close(code=1000, reason="Forward task terminated")
                return
            message = await ws_a.receive()
            if message.get("type") == "websocket.disconnect":
                close_event.set()
                return
            await ws_b.send(message["text"])
    except Exception as _:
        close_event.set()
        await ws_a.close(code=1001, reason="Forward task error")
        raise


async def reverse(
        ws_a: WebSocket,
        ws_b,
        lab_id: str,
        session_id: str,
        regex_for_status: str,
        close_event: asyncio.Event
):
    session_key = f"lab:{lab_id}:session:{session_id}"
    try:
        while True:
            if close_event.is_set():
                await ws_a.close(code=1000, reason="Reverse task terminated")
                return
            try:
                data = await asyncio.wait_for(ws_b.recv(), timeout=0.5)
                commands = match_commands(data, regex_for_status)
                if commands:
                    session_data_ttl = await redis_client.ttl(session_key)
                    session_data = UserSession.model_validate_json(
                        await redis_client.get(session_key)
                    )
                    last_task = await get_last_incomplete_task(session_data)
                    if not last_task:
                        close_event.set()
                        await ws_a.close(
                            code=4444,
                            reason="All tasks are completed, we are waiting for the results."
                        )
                        return
                    for command in commands:
                        if re.match(last_task.regex, command):
                            if await complete_last_incomplete_task(session_data):
                                await redis_client.setex(
                                    session_key,
                                    session_data_ttl,
                                    session_data.model_dump_json()
                                )
                            break
                await ws_a.send_text(data)
            except asyncio.TimeoutError:
                continue
    except Exception as _:
        if not close_event.is_set():
            close_event.set()
            await ws_a.close(code=1001, reason="Reverse task error")
        raise


@app.websocket("/ws/{lab_id}/{session_id}")
async def websocket_endpoint(websocket: WebSocket, lab_id: str, session_id: str):
    await websocket.accept()
    session_key = f"lab:{lab_id}:session:{session_id}"
    if not await redis_client.exists(session_key):
        await websocket.close(code=4004, reason="Session not found")
        return

    session_data = UserSession.model_validate_json(await redis_client.get(session_key))
    last_task_status = await get_last_incomplete_task(session_data)
    if last_task_status is None:
        # DO NOT CHANGE CODE
        await websocket.close(code=4444, reason="All tasks are completed, we are waiting for the results.")
        return

    token = get_ws_client_token(session_data.connection)

    if token is None:
        await websocket.close(code=4004, reason="WebSSH does not return token for connection")
        return

    try:
        async with websockets.connect(f"ws://{WEBSSH_SOCKET}/ws?id={token}") as ws_end:
            if session_data.connection.command_after_login:
                await ws_end.send(json.dumps({"data": f"{session_data.connection.command_after_login}\r"}))

            close_event = asyncio.Event()
            fwd_task = asyncio.create_task(forward(websocket, ws_end, close_event))
            rev_task = asyncio.create_task(
                reverse(websocket, ws_end, lab_id, session_id, session_data.connection.regex_for_status, close_event)
            )
            await asyncio.gather(fwd_task, rev_task)
    except ConnectionClosedOK:
        await websocket.close(code=1000, reason="Connection closed normally")
    except Exception as _:
        await websocket.close(code=1001, reason="Unexpected error")
