import os
import sqlite3
from datetime import datetime
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI(title="MecaBot API", version="0.4")

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

DB_PATH = os.path.join(os.path.dirname(__file__), "mecabot.db")


# ----------------------------
# Database helpers (SQLite)
# ----------------------------
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_key TEXT NOT NULL,
            vehicle_json TEXT,
            created_at TEXT NOT NULL
        );
        """)
        conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sessions_vehicle_key
        ON sessions(vehicle_key);
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );
        """)
        conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_messages_session_id
        ON messages(session_id);
        """)


@app.on_event("startup")
def on_startup():
    init_db()


def make_vehicle_key(v: Dict[str, Any]) -> str:
    # clé stable pour "même voiture" (tu peux l'améliorer plus tard)
    parts = [
        (v.get("make") or "").strip().lower(),
        (v.get("model") or "").strip().lower(),
        str(v.get("year") or "").strip(),
        (v.get("engine") or "").strip().lower(),
        str(v.get("mileage_km") or "").strip(),  # optionnel, mais ok pour V1
    ]
    return "|".join(parts)


def get_or_create_session(vehicle_key: str, vehicle_json: str) -> int:
    with db() as conn:
        row = conn.execute(
            "SELECT id FROM sessions WHERE vehicle_key = ? ORDER BY id DESC LIMIT 1",
            (vehicle_key,),
        ).fetchone()
        if row:
            return int(row["id"])

        now = datetime.utcnow().isoformat()
        cur = conn.execute(
            "INSERT INTO sessions(vehicle_key, vehicle_json, created_at) VALUES(?,?,?)",
            (vehicle_key, vehicle_json, now),
        )
        return int(cur.lastrowid)


def add_message(session_id: int, role: str, content: str) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO messages(session_id, role, content, created_at) VALUES(?,?,?,?)",
            (session_id, role, content, datetime.utcnow().isoformat()),
        )


def fetch_history(session_id: int, limit: int = 12) -> List[Dict[str, str]]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT role, content
            FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
    # on renvoie dans l'ordre chronologique
    rows = list(reversed(rows))
    return [{"role": r["role"], "content": r["content"]} for r in rows]


# ----------------------------
# Models
# ----------------------------
class VehicleContext(BaseModel):
    make: Optional[str] = None
    model: Optional[str] = None
    year: Optional[int] = None
    engine: Optional[str] = None
    mileage_km: Optional[int] = None
    dtc_codes: Optional[List[str]] = None


class ChatRequest(BaseModel):
    message: str
    vehicle: Optional[VehicleContext] = None
    session_id: Optional[int] = None  # <-- NOUVEAU


class ChatResponse(BaseModel):
    answer: str
    session_id: int  # <-- NOUVEAU


SYSTEM_PROMPT = """
Tu es MecaBot, assistant expert en diagnostic automobile.

Objectif:
Aider à diagnostiquer méthodiquement, en priorité avec des tests simples, avant de proposer des remplacements de pièces.

Règles:
- Si des infos manquent, pose AU MAXIMUM 5 questions, les plus utiles.
- Donne ensuite un plan de tests en 2 niveaux:
  1) Sans outil (visuel + 1 test facile)
  2) Avec OBD (données + interprétation)
- Ne conseille pas de remplacer une pièce sans test.
- Sois concret: quoi faire, où regarder, quoi mesurer, et comment interpréter.
- Évite les questions dont la réponse est déjà dans le contexte véhicule ou évidente.
- Si danger (freins, direction, airbag, levage, haute tension): avertissement clair, propose une option pro.
- Ne commente jamais ton raisonnement interne ou la gestion des questions (ne dis pas "question déjà connue", ne mets pas de notes entre crochets). Si une info est déjà donnée, utilise-la et avance.

Format obligatoire:
A) Résumé (1-2 phrases)
B) Questions (max 5) (si rien: "OK")
C) Hypothèses (Top 3) avec:
   - Pourquoi
   - Indice typique (ce qui confirmerait)
D) Tests (ordre + interprétation)
   - Niveau 1: sans outil
   - Niveau 2: avec OBD (STFT/LTFT, température LDR, MAF/MAP, O2)
E) Prochaines actions (si X alors Y)
F) Sécurité (1-3 lignes)
"""

MECH_RULES = """
Rappels diagnostic (style atelier, très concret):

Seuils utiles:
- Corrections OK: STFT/LTFT environ -5% à +5%.
- Suspect: au-delà de +10% (pauvre) ou -10% (riche).
- Fort: au-delà de +20% -> problème probable.

P0171 (mélange pauvre, banc 1):
- Priorité: chercher une prise d'air avant de remplacer des pièces.
- Si LTFT > +10% surtout au ralenti: prise d'air/PCV/collecteur/manchon papillon très probable.
- Si LTFT monte surtout en charge/régime: MAF qui sous-estime OU pression carburant faible (pompe/filtre/régulateur).
- Odeur d'essence + à-coups: possible raté d'allumage (carburant imbrûlé) même si code pauvre. Penser bougies/bobines.

Tests niveau 1 (sans outil) à proposer en priorité:
1) Inspection manchon d'admission + colliers + durites dépression/PCV + joint collecteur.
2) Test "variation ralenti" autour admission: pulvériser très légèrement nettoyant frein autour zones suspectes
   (si régime change -> fuite probable).
3) Bougies: état/couleur/écartement. Si ratés: intervertir bobine/bougie si possible.

OBD:
- STFT/LTFT: noter ralenti puis 2500 rpm stabilisé.
- O2 amont: doit osciller rapidement à chaud (si figée -> suspect).
- MAF/MAP: cohérence avec régime.
- Temp LDR: cohérente.

Ratés P030x:
- Interversion bobine/bougie cyl X: si le raté suit -> pièce.
- Sinon: injecteur, compression, prise d'air locale.

Toujours donner un ordre d'action clair: "Commence par..." puis "Si OK, passe à..."
"""


def vehicle_to_text(v: Optional[VehicleContext]) -> str:
    if not v:
        return "Véhicule: non précisé\nCodes défaut: Aucun"
    parts = []
    if v.make: parts.append(v.make)
    if v.model: parts.append(v.model)
    if v.year: parts.append(str(v.year))
    if v.engine: parts.append(v.engine)
    if v.mileage_km: parts.append(f"{v.mileage_km} km")
    dtc = ", ".join(v.dtc_codes) if v.dtc_codes else "Aucun"
    return f"Véhicule: {' / '.join(parts) if parts else 'non précisé'}\nCodes défaut: {dtc}"

    from fastapi import HTTPException

@app.get("/history/{session_id}")
def history(session_id: int):
    try:
        msgs = fetch_history(session_id, limit=200)
        return {"session_id": session_id, "messages": msgs}
    except Exception:
        raise HTTPException(status_code=404, detail="Session introuvable")

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    # session / mémoire
    v_dict = (req.vehicle.model_dump() if req.vehicle else {})
    vehicle_key = make_vehicle_key(v_dict)
    vehicle_json = str(v_dict)

    session_id = req.session_id
    if not session_id:
        session_id = get_or_create_session(vehicle_key, vehicle_json)

    # historique stocké serveur
    history = fetch_history(session_id, limit=12)

    context_text = vehicle_to_text(req.vehicle)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.append({"role": "system", "content": f"Contexte utilisateur:\n{context_text}"})
    messages.append({"role": "system", "content": MECH_RULES})

    for m in history:
        messages.append({"role": m["role"], "content": m["content"]})

    # ajoute le message user en mémoire AVANT l'appel IA
    add_message(session_id, "user", req.message)
    messages.append({"role": "user", "content": req.message})

    resp = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=messages,
        temperature=0.3,
    )

    answer = resp.choices[0].message.content.strip()

    # stocke la réponse
    add_message(session_id, "assistant", answer)

    return ChatResponse(answer=answer, session_id=session_id)