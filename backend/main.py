"""FastAPI entry point for the reservation application."""
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.database import Base, engine, get_db
from backend.models import Reservation
from backend.schemas import ReservationInput, ReservationOut, SummaryOut
from backend.service import ReservationService
from backend.config import get_setting

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="Campus Activity Reservations", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "reachable"}


@app.get("/reservations", response_model=list[ReservationOut])
def get_reservations(room: str | None = Query(default=None), db: Session = Depends(get_db)):
    return ReservationService(db).list_reservations(room)


@app.post("/reservations", response_model=ReservationOut, status_code=status.HTTP_201_CREATED)
def post_reservation(data: ReservationInput, db: Session = Depends(get_db)):
    if get_setting("MAINTENANCE_MODE", "false").casefold() == "true":
        raise HTTPException(status_code=503, detail="Maintenance in progress; writes are temporarily paused.")
    try:
        row = ReservationService(db).create_reservation(data)
        logger.info("Created reservation id=%s room=%s", row.id, row.room_name)
        return row
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        logger.exception("Reservation creation failed")
        raise


@app.patch("/reservations/{reservation_id}", response_model=ReservationOut)
def patch_reservation(reservation_id: int, data: ReservationInput, db: Session = Depends(get_db)):
    if get_setting("MAINTENANCE_MODE", "false").casefold() == "true":
        raise HTTPException(status_code=503, detail="Maintenance in progress; writes are temporarily paused.")
    try:
        row = ReservationService(db).update_reservation(reservation_id, data)
        if row is None:
            raise HTTPException(status_code=404, detail="Reservation not found")
        return row
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        logger.exception("Reservation update failed id=%s", reservation_id)
        raise


@app.get("/summary/stats", response_model=SummaryOut)
def get_summary(db: Session = Depends(get_db)):
    return ReservationService(db).summary()
