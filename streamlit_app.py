"""
Staff chat app for the jewellery shop agent, built with Streamlit.

Uses the same database, tools and rules as jewellery_agent.py.

Settings (Streamlit Cloud: App settings > Secrets; locally: environment variables):
    OPENROUTER_API_KEY  your OpenRouter key (openrouter.ai/keys)
    STAFF_USERS         username:password pairs, comma-separated, e.g. "ravi:StrongPass1,meena:Pass2"

Run locally:
    pip install -r requirements.txt
    streamlit run streamlit_app.py
"""
import hmac
import os

import streamlit as st
from openai import APIError

import jewellery_agent as agent


def setting(name, default=""):
    """Read a value from Streamlit secrets first, then environment variables."""
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return os.environ.get(name, default)


def parse_staff(raw):
    users = {}
    for pair in raw.split(","):
        if ":" in pair:
            user, pw = pair.split(":", 1)
            users[user.strip()] = pw.strip()
    return users


st.set_page_config(page_title="Jewellery Shop", page_icon="💍")
st.title("Jewellery Shop")

STAFF = parse_staff(setting("STAFF_USERS"))
if not STAFF:
    st.error("No staff accounts configured. Add STAFF_USERS in the app secrets.")
    st.stop()

if not setting("OPENROUTER_API_KEY"):
    st.error("OPENROUTER_API_KEY is not configured.")
    st.stop()

# Only free models are used, so the app can never bill you by accident.
@st.cache_resource(ttl=3600)
def choose_model(key):
    return agent.pick_free_model(key)


manual = setting("OPENROUTER_MODEL")
if manual:
    if not manual.endswith(":free"):
        st.error("OPENROUTER_MODEL must end in ':free'. Remove it to let the app pick a free model automatically.")
        st.stop()
    agent.MODEL = manual
else:
    try:
        agent.MODEL = choose_model(setting("OPENROUTER_API_KEY"))
    except Exception as exc:
        st.error(f"Could not find a free OpenRouter model: {exc}")
        st.stop()

agent.init_db()


# ---------------------------------------------------------------- login

def login_screen():
    with st.form("login"):
        user = st.text_input("Username")
        pw = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in")
    if submitted:
        expected = STAFF.get(user.strip(), "")
        ok = bool(expected) and hmac.compare_digest(expected.encode(), pw.encode())
        if ok:
            st.session_state.user = user.strip()
            st.rerun()
        else:
            st.error("Wrong username or password.")


if "user" not in st.session_state:
    login_screen()
    st.stop()


# ---------------------------------------------------------------- chat

if "api_messages" not in st.session_state:
    st.session_state.api_messages = []   # history sent to the model
    st.session_state.shown = []          # (role, text) pairs shown on screen

top = st.columns([4, 1])
top[0].caption(f"Signed in as {st.session_state.user}")
if top[1].button("Log out"):
    st.session_state.clear()
    st.rerun()

for role, text in st.session_state.shown:
    with st.chat_message(role):
        st.write(text)

prompt = st.chat_input("e.g. Add customer Priya Shah, phone 0300-1234567")
if prompt:
    prompt = prompt[:2000]
    st.session_state.shown.append(("user", prompt))
    with st.chat_message("user"):
        st.write(prompt)

    client = agent.make_client(setting("OPENROUTER_API_KEY"))
    messages = st.session_state.api_messages
    messages.append({"role": "user", "content": prompt})
    try:
        with st.spinner("Working..."):
            answer = agent.run_turn(client, messages)
    except Exception as exc:
        messages.pop()
        answer = f"The agent could not respond. Error: {type(exc).__name__}: {exc}"

    # Keep the model history short so requests stay fast and cheap.
    if len(messages) > 60:
        del messages[:len(messages) - 60]

    st.session_state.shown.append(("assistant", answer))
    with st.chat_message("assistant"):
        st.write(answer)
