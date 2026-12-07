"""Streamlit interface for browsing and adding campus activity reservations."""
from datetime import datetime, timedelta

import pandas as pd
import streamlit as st
import httpx

from api_client import get_json, send_json

st.set_page_config(page_title="Activity Reservations", layout="wide")
st.title("Campus Activity Reservations")
st.caption("Manage campus activities and rooms through FastAPI. The API checks for room conflicts when a reservation is submitted.")
st.caption("Times are interpreted in the app server's local timezone and stored in UTC.")

try:
    stats = get_json("/summary/stats")
    reservations = get_json("/reservations")
except (httpx.HTTPError, ValueError) as exc:
    st.error(f"Could not connect to the backend API: {exc}")
    st.stop()

left, middle, right = st.columns(3)
left.metric("Reservations", stats["reservation_count"])
middle.metric("Expected attendees", stats["total_attendees"])
right.metric("Rooms in use", len(stats["rooms"]))

default_start = datetime.now().replace(second=0, microsecond=0) + timedelta(days=1)
default_end = default_start + timedelta(hours=1)

with st.expander("Create a reservation", expanded=True):
    with st.form("reservation_form"):
        a, b = st.columns(2)
        event_name = a.text_input("Activity name", placeholder="Python Study Group")
        room_name = b.text_input("Room", placeholder="Room A")
        organizer = a.text_input("Organizer", placeholder="Alex Chen")
        attendees = b.number_input("Expected attendees", min_value=1, max_value=500, value=10)
        start_date = a.date_input("Start date", value=default_start.date())
        start_time = a.time_input("Start time", value=default_start.time())
        end_date = b.date_input("End date", value=default_end.date())
        end_time = b.time_input("End time", value=default_end.time())
        submitted = st.form_submit_button("Submit reservation")
    start = datetime.combine(start_date, start_time)
    end = datetime.combine(end_date, end_time)
    if submitted:
        payload = {"event_name": event_name, "room_name": room_name, "organizer": organizer,
                   "starts_at": start.astimezone().isoformat(), "ends_at": end.astimezone().isoformat(), "attendees": attendees}
        try:
            send_json("POST", "/reservations", payload)
            st.success("Reservation created.")
            st.rerun()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.json().get("detail", exc.response.text)
            st.error(f"Submission failed: {detail}")
        except httpx.HTTPError as exc:
            st.error(f"Request failed: {exc}")

st.subheader("Reservations")
room_filter = st.text_input("Filter by room (leave blank to show all)")
visible = [r for r in reservations if not room_filter or room_filter.casefold() in r["room_name"].casefold()]
if visible:
    frame = pd.DataFrame(visible)
    frame["starts_at"] = pd.to_datetime(frame["starts_at"])
    frame["ends_at"] = pd.to_datetime(frame["ends_at"])
    st.dataframe(frame[["event_name", "room_name", "organizer", "starts_at", "ends_at", "attendees"]], use_container_width=True, hide_index=True)
    st.subheader("Expected attendees by room")
    chart = pd.DataFrame(stats["rooms"].items(), columns=["Room", "Attendees"])
    if not chart.empty:
        st.bar_chart(chart, x="Room", y="Attendees")
else:
    st.info("There are no reservations matching this filter.")

