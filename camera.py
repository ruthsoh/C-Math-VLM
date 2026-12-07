
import streamlit as st
from PIL import Image
import io

def camera_upload(label, key):

    photo = st.camera_input(
        label,
        key=key
    )

    if photo is None:
        return None

    image = Image.open(photo)

    # Convert to JPEG bytes
    output = io.BytesIO()

    image.convert("RGB").save(
        output,
        format="JPEG",
        quality=90
    )

    return output.getvalue()
