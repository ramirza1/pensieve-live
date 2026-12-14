"""
The Pensieve has moved to https://pensieve.rehanmirza.net

This tiny app keeps the old pensieve-live.streamlit.app address working (it's linked
from older blog posts) and points visitors to the new site. The old search app is
kept in git history under the tag `streamlit-final`.
"""

from urllib.parse import urlencode

import streamlit as st

NEW_SITE = "https://pensieve.rehanmirza.net/"

st.set_page_config(page_title="Pensieve has moved", page_icon="🧠", layout="centered")

# Carry an old ?q=... search over to the new site, which reads the same parameter.
q = st.query_params.get("q", "")
target = NEW_SITE + ("?" + urlencode({"q": q}) if q else "")

st.markdown("<div style='height:12vh'></div>", unsafe_allow_html=True)
st.title("🧠 The Pensieve has moved")
st.markdown(
    "My searchable archive of papers and research notes now lives at "
    f"**[pensieve.rehanmirza.net]({target})**: faster, always on, and updated "
    "whenever I add a note."
)
st.link_button("Go to the new Pensieve →", target, type="primary")
st.caption("See more of my work at [rehanmirza.net](https://rehanmirza.net).")
