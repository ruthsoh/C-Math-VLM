import streamlit as st
import requests
import pandas as pd
import io
import os
import re
from camera import camera_upload
from rendering import display_math

# ----------------------------------------
# PAGE CONFIGURATION
# ----------------------------------------

st.set_page_config(
    page_title="C-Math Web Marker",
    page_icon="📐",
    layout="wide"
)

# ----------------------------------------
# BACKEND CONNECTION
# ----------------------------------------

try:
    API_BASE_URL = st.secrets["API_BASE_URL"]
except Exception:
    API_BASE_URL = os.getenv(
        "API_BASE_URL",
        "http://127.0.0.1:8000"
    ).rstrip("/")

# Each browser session gets its own API session.
if "api_session" not in st.session_state:
    st.session_state.api_session = requests.Session()

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False

if "admin_logged_in" not in st.session_state:
    st.session_state.admin_logged_in = False

def api_request(method, path, **kwargs):

    response = st.session_state.api_session.request(
        method,
        API_BASE_URL + "/api" + path,
        timeout=300,
        **kwargs
    )

    if not response.ok:
        try:
            message = response.json().get(
                "detail", "Request failed"
            )
        except Exception:
            message = response.text

        raise RuntimeError(message)

    if response.status_code == 204:
        return None

    return response.json()


# ----------------------------------------
# LOGIN PAGE
# ----------------------------------------


def login_page():

    st.title("📐 C-Math Web Marker")

    page = st.radio(
        "Select an option",
        [
            "Tutor Login",
            "Create Account",
            "Administrator Login"
        ],
        horizontal=True
    )

    # ----------------------------------------
    # TUTOR LOGIN
    # ----------------------------------------

    if page == "Tutor Login":

        st.subheader("Tutor Login")

        with st.form("login_form"):

            username = st.text_input("Username")

            password = st.text_input(
                "Password",
                type="password"
            )

            submitted = st.form_submit_button(
                "Login",
                use_container_width=True
            )

            if submitted:

                try:

                    api_request(
                        "POST",
                        "/auth/login",
                        data={
                            "username": username,
                            "password": password
                        }
                    )

                    st.session_state.logged_in = True

                    st.rerun()

                except Exception as e:

                    st.error(str(e))

    # ----------------------------------------
    # CREATE TUTOR ACCOUNT
    # ----------------------------------------

    elif page == "Create Account":

        st.subheader("Create Tutor Account")

        st.info(
            "You must have a valid invitation code "
            "provided by the website administrator."
        )

        with st.form("register_form"):

            username = st.text_input(
                "Create Username"
            )

            password = st.text_input(
                "Create Password",
                type="password"
            )

            confirm_password = st.text_input(
                "Confirm Password",
                type="password"
            )

            invitation_code = st.text_input(
                "Tutor Invitation Code",
                type="password"
            )

            submitted = st.form_submit_button(
                "Create Account",
                use_container_width=True
            )

            if submitted:

                if password != confirm_password:

                    st.error("Passwords do not match.")

                elif len(password) < 12:

                    st.error(
                        "Password must contain at least 12 characters."
                    )

                else:

                    try:

                        result = api_request(
                            "POST",
                            "/auth/register",
                            data={
                                "username": username,
                                "password": password,
                                "invitation_code": invitation_code
                            }
                        )

                        st.success(result["message"])

                        st.info(
                            "Your account has been created. "
                            "Please select Tutor Login to sign in."
                        )

                    except Exception as e:

                        st.error(str(e))
    else:

        admin_login_page()


def admin_login_page():

    st.title("Administrator Login")

    st.write(
        "Sign in to manage tutor accounts and invitation codes."
    )

    with st.form("admin_login_form"):

        username = st.text_input(
            "Administrator Username"
        )

        password = st.text_input(
            "Administrator Password",
            type="password"
        )

        submitted = st.form_submit_button(
            "Login",
            use_container_width=True
        )

    if submitted:

        try:

            api_request(
                "POST",
                "/auth/admin/login",
                data={
                    "username": username,
                    "password": password
                }
            )

            # Check whether the administrator cookie was saved.
            cookies = st.session_state.api_session.cookies

            if "cmath_admin_session" not in cookies:
                st.error(
                    "Administrator login succeeded, but the administrator "
                    "session cookie was not saved."
                )
                return

            st.session_state.admin_logged_in = True

            st.success("Administrator login successful.")

            st.rerun()

        except Exception as e:

            st.error(str(e))



def invitation_management_section():

    st.subheader("Invitation Code Management")

    st.write(
        "Generate invitation codes for authorised tutors."
    )

    if st.button(
        "Generate New Invitation Code",
        use_container_width=True
    ):

        try:

            result = api_request(
                "POST",
                "/admin/invitations/generate"
            )

            st.session_state.latest_invitation_code = (
                result["invitation_code"]
            )

            st.session_state.latest_invitation_expiry = (
                result["expires_at"]
            )

        except Exception as e:

            st.error(str(e))

    # Display the generated code.
    code = st.session_state.get(
        "latest_invitation_code"
    )

    if code:

        st.success("Invitation code generated successfully!")

        st.write("**Your invitation code:**")

        st.code(code, language=None)

        st.caption(
            "This code expires after 7 days and can only be used once. "
            "Share it privately with the authorised tutor."
        )

        st.write(
            "Expiry:",
            st.session_state.latest_invitation_expiry
        )



def tutor_management_section():

    st.subheader("Registered Tutors")

    try:

        tutors = api_request(
            "GET",
            "/admin/tutors"
        )

    except Exception as e:

        st.error(
            f"Unable to retrieve tutor accounts: {e}"
        )

        return

    if not tutors:

        st.info("No tutor accounts have been registered.")

        return

    # Display total number of registered tutors.
    total_tutors = len(tutors)

    active_tutors = sum(
        1 for tutor in tutors
        if tutor["is_active"]
    )

    inactive_tutors = total_tutors - active_tutors

    col1, col2, col3 = st.columns(3)

    col1.metric(
        "Total Tutors",
        total_tutors
    )

    col2.metric(
        "Active Tutors",
        active_tutors
    )

    col3.metric(
        "Deactivated Tutors",
        inactive_tutors
    )

    st.divider()

    # Display individual tutor accounts.
    for tutor in tutors:

        tutor_id = tutor["tutor_id"]
        username = tutor["username"]
        is_active = tutor["is_active"]
        created_at = tutor["created_at"]

        with st.container(border=True):

            col1, col2 = st.columns([3, 1])

            with col1:

                st.write(f"**{username}**")

                st.caption(
                    f"Tutor ID: {tutor_id}"
                )

                st.caption(
                    f"Registered: {created_at}"
                )

                if is_active:

                    st.success("Account Status: Active")

                else:

                    st.error("Account Status: Deactivated")

            with col2:

                if is_active:

                    if st.button(
                        "Deactivate",
                        key=f"deactivate_{tutor_id}"
                    ):

                        try:

                            api_request(
                                "POST",
                                f"/admin/tutors/{tutor_id}/deactivate"
                            )

                            st.success(
                                f"{username} has been deactivated."
                            )

                            st.rerun()

                        except Exception as e:

                            st.error(str(e))

                else:

                    if st.button(
                        "Reactivate",
                        key=f"reactivate_{tutor_id}"
                    ):

                        try:

                            api_request(
                                "POST",
                                f"/admin/tutors/{tutor_id}/reactivate"
                            )

                            st.success(
                                f"{username} has been reactivated."
                            )

                            st.rerun()

                        except Exception as e:

                            st.error(str(e))

# ----------------------------------------
# MAIN APPLICATION
# ----------------------------------------

def admin_dashboard():

    st.title("Administrator Dashboard")

    st.write(
        "Manage tutor accounts and registration invitation codes."
    )

    if st.button(
        "Logout",
        key="admin_logout"
    ):

        try:

            api_request(
                "POST",
                "/auth/admin/logout"
            )

        except Exception as e:

            st.warning(f"Logout request: {e}")

        st.session_state.admin_logged_in = False

        st.session_state.api_session = requests.Session()

        st.rerun()

    st.divider()

    # Invitation code management.
    invitation_management_section()

    st.divider()

    # Tutor account management.
    tutor_management_section()

def main_page():

    st.title("📐 C-Math Web Marker")

    st.write(
        "Upload a mark scheme and student scripts, "
        "then review the VLM-generated marking results. "
        "AI marks are a suggestion only."
    )

    if st.button("Logout"):
        logout()

    st.divider()

    AVAILABLE_MODELS = {
        "Nemotron 3.5 Super": "nvidia/nemotron-3.5-super-vl:free",
        "Nemotron 3 Nano Omni": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
    }

    selected_model_name = st.selectbox(
        "Select VLM Model",
        options=list(AVAILABLE_MODELS.keys()),
        key="model_selector"
    )

    selected_model = AVAILABLE_MODELS[selected_model_name]

    st.session_state.selected_model = selected_model

    tab1, tab2, tab3 = st.tabs([
            "Mark Scheme",
            "Student Scripts",
            "Reports"
        ])
    
    with tab1:
        mark_scheme_section()

    with tab2:
        student_script_section()

    with tab3:

        if "marking_results" in st.session_state:
            display_results()
            generate_reports(
                st.session_state.marking_results
            )
        else:
            st.info(
                "Mark student scripts before generating reports."
            )

    # Further application features go here.


def logout():

    try:
        api_request("POST", "/auth/logout")
    except Exception:
        pass

    # Clear tutor-specific state
    keys_to_clear = [
        "logged_in",
        "current_scheme",
        "marking_results",
        "uploaded_scripts",
        "selected_model",
        "script_groups",
        "assessment_name",
        "student_names",
        "scheme_camera",
        "script_camera",
        "scheme_upload",
        "student_upload"
    ]

    for key in keys_to_clear:
        st.session_state.pop(key, None)

    # Discard the old API session and its cookies
    st.session_state.pop("api_session", None)

    st.session_state.api_session = requests.Session()

    st.session_state.logged_in = False

    st.rerun()


def mark_scheme_section():

    st.header("1. Mark Scheme")

    scheme_name = st.text_input(
        "Mark Scheme Name",
        placeholder="e.g. Tutorial 1 - Vectors"
    )
    
    scheme_photo = camera_upload(
        "Take a photo of the marking scheme",
        "scheme_camera"
    )

    if scheme_photo:
        st.image(scheme_photo, caption="Captured mark scheme")

    uploaded_schemes = st.file_uploader(
        "Upload Mark Scheme",
        type=["pdf", "jpg", "jpeg", "png"],
        accept_multiple_files=True,
        key="scheme_upload"
    )

    if uploaded_schemes:

        st.write("Selected files:")

        for file in uploaded_schemes:
            st.write("📄", file.name)

    if st.button("Read Mark Scheme"):

        if not uploaded_schemes and not scheme_photo:

            st.warning("Please upload a marking scheme or take a photo.")
            return

        else:

            files = [
                (
                    "files",
                    (
                        file.name,
                        file.getvalue(),
                        file.type or "application/octet-stream"
                    )
                )
                for file in uploaded_schemes
            ]

            if scheme_photo:
                files.append(
                    (
                        "files",
                        (
                            "camera_scheme.jpg",
                            scheme_photo,
                            "image/jpeg"
                        )
                    )
                )

            with st.spinner("Reading mark scheme..."):

                try:

                    result = api_request(
                        "POST",
                        "/markschemes",
                        data={
                            "name": scheme_name or "Untitled",
                            "model": st.session_state.selected_model
                        },
                        files=files
                    )

                    st.success(
                        f"Successfully read "
                        f"{len(result['questions'])} questions."
                    )

                    st.session_state.current_scheme = result

                except Exception as e:

                    st.error(str(e))

    # Display extracted mark scheme

    
    scheme = st.session_state.get("current_scheme")

    if scheme:

        st.subheader("Review Extracted Mark Scheme")

        st.info(
            "Please check the extracted answers and marking criteria "
            "before using this scheme."
        )

        edited_questions = []

        for qi, question in enumerate(scheme["questions"]):

            with st.expander(
                f"Question {question['question']}",
                expanded=True
            ):

                edited = dict(question)

                edited["answer"] = st.text_area(
                    "Expected Answer",
                    value=question.get("answer", ""),
                    key=f"scheme_answer_{scheme['id']}_{qi}"
                )

                st.caption("Rendered Preview")
                display_math(edited["answer"])

                edited["working"] = st.text_area(
                    "Expected Working",
                    value=question.get("working", ""),
                    key=f"scheme_working_{scheme['id']}_{qi}"
                )

                st.caption("Rendered Preview")
                display_math(edited["working"])

                edited["conditions"] = st.text_area(
                    "Conditions",
                    value=question.get("conditions", ""),
                    key=f"scheme_conditions_{scheme['id']}_{qi}"
                )

                st.caption("Rendered Preview")
                display_math(edited["conditions"])

                st.write("Marking Criteria")

                for mark_type, components in question["marks"].items():

                    st.write(f"**{mark_type} Marks**")

                    for component in components:

                        st.write(f"**{component['value']} marks**")
                        display_math(component["evidence"])

                edited_questions.append(edited)

    if st.button("Save and Confirm Mark Scheme"):

        updated_scheme = {
            "name": scheme["name"],
            "questions": edited_questions
        }

        try:

            result = api_request(
                "PUT",
                f"/markschemes/{scheme['id']}",
                json=updated_scheme
            )

            st.session_state.current_scheme = result

            st.success("Mark scheme successfully updated.")

        except Exception as e:

            st.error(str(e))



def student_script_section():

    st.header("2. Student Scripts")

    st.subheader("Organise Student Scripts")

    assessment_name = st.text_input(
        "Assessment Name",
        placeholder="e.g. Computing Mathematics Test 1"
    )

    # Retrieve available mark schemes

    try:

        schemes = api_request(
            "GET",
            "/markschemes"
        )

    except Exception as e:

        st.error(str(e))
        return

    if not schemes:

        st.warning(
            "Please upload a mark scheme before marking scripts."
        )
        return

    # Mark scheme selection

    selected_scheme = st.selectbox(
        "Select Mark Scheme",
        schemes,
        format_func=lambda x: (
            f"{x['name']} ({x['questions']} questions)"
        )
    )

    # Student script uploads

    script_photo = camera_upload(
        "Take a photo of a student script",
        "script_camera"
    )

    if script_photo:
        st.image(script_photo, caption="Captured student script")

    uploaded_scripts = st.file_uploader(
        "Upload Student Scripts",
        type=["pdf", "jpg", "jpeg", "png"],
        accept_multiple_files=True,
        key="student_upload"
    )

    # Redaction setting

    redact = st.slider(
        "Black out top percentage of page",
        min_value=0,
        max_value=60,
        value=0
    )

    if uploaded_scripts:

        st.write("Uploaded scripts:")

        for file in uploaded_scripts:
            st.write("📄", file.name)

    # Start marking

    if st.button(
        "Mark Scripts",
        type="primary",
        use_container_width=True
    ):

        if not uploaded_scripts and not script_photo:

            st.warning("Please upload student scripts or take a photo.")
            return

        files = [
            (
                "files",
                (
                    file.name,
                    file.getvalue(),
                    file.type or "application/octet-stream"
                )
            )
            for file in uploaded_scripts
        ]

        if script_photo:
            files.append(
                (
                    "files",
                    (
                        "camera_script.jpg",
                        script_photo,
                        "image/jpeg"
                    )
                )
            )

        with st.spinner(
            "VLM is marking the student scripts..."
        ):

            try:

                result = api_request(
                    "POST",
                    "/grade",
                    data={
                        "markscheme_id": selected_scheme["id"],
                        "model": st.session_state.selected_model,
                    },
                    files=files
                )

                st.session_state.marking_results = (
                    result["results"]
                )

                st.session_state.uploaded_scripts = {
                    file.name: file.getvalue()
                    for file in uploaded_scripts
                }

                st.success("Marking completed!")

            except Exception as e:

                st.error(str(e))

    # Display marking results


def display_results():

    st.header("3. Marking Results")

    results = st.session_state.marking_results

    for ri, result in enumerate(results):

        if not result["ok"]:

            st.error(
                f"{result['filename']}: {result['error']}"
            )
            continue



        with st.expander(
            result["filename"],
            expanded=True
        ):

            total = result["total"]
            possible = result["possible"]

            percentage = (
                total / possible * 100
                if possible > 0 else 0
            )

            col1, col2, col3 = st.columns(3)

            col1.metric(
                "Total Marks",
                f"{total} / {possible}"
            )

            col2.metric(
                "Percentage",
                f"{percentage:.1f}%"
            )

            col3.metric(
                "Questions",
                len(result["questions"])
            )

            st.divider()

            # Display individual questions

            for qi, question in enumerate(
                result["questions"]
            ):

                st.subheader(
                    f"Question {question['question']}"
                )

                st.write("**Student Answer:**")
                display_math(question["student_answer"])

                if question["needs_review"]:

                    st.warning(
                        "This question requires tutor review."
                    )

                for ci, component in enumerate(
                    question["components"]
                ):

                    maximum = component["max"]
                    awarded = component["awarded"]

                    if component["type"] == "Penalty":

                        minimum = maximum
                        max_value = 0.0

                    else:

                        minimum = 0.0
                        max_value = maximum

                    new_mark = st.number_input(
                        f"{component['type']} Mark "
                        f"(Maximum: {maximum})",
                        min_value=float(minimum),
                        max_value=float(max_value),
                        value=float(awarded),
                        step=0.5,
                        key=f"mark_{ri}_{qi}_{ci}"
                    )

                    component["awarded"] = new_mark

                    st.write("**Marking Scheme Evidence:**")
                    display_math(component["evidence"])

                    st.write("**Reason for Awarding Marks:**")
                    display_math(component["reason"])

                question["total"] = max(
                    0,
                    sum(
                        c["awarded"]
                        for c in question["components"]
                    )
                )

            # Recalculate total after manual adjustments

            result["total"] = sum(
                q["total"]
                for q in result["questions"]
            )

            st.success(
                f"Updated total: {result['total']} / {possible}"
            )



def generate_reports(results):

    marks_rows = []
    detailed_rows = []

    for result in results:

        if not result["ok"]:
            continue

        for question in result["questions"]:

            question_total = 0
            question_maximum = 0

            for component in question["components"]:

                awarded = component["awarded"]
                maximum = component["max"]

                question_total += awarded

                # Penalty components should not increase
                # the maximum available marks.
                if component["type"] != "Penalty":
                    question_maximum += maximum

                detailed_rows.append({
                    "Student": result["filename"],
                    "Question": question["question"],
                    "Mark Type": component["type"],
                    "Marks Awarded": awarded,
                    "Maximum Marks": maximum,
                    "Evidence": component["evidence"],
                    "Reason": component["reason"]
                })

            marks_rows.append({
                "Student": result["filename"],
                "Question": question["question"],
                "Marks Awarded": question_total,
                "Maximum Marks": question_maximum
            })

    marks_df = pd.DataFrame(marks_rows)
    detailed_df = pd.DataFrame(detailed_rows)

    marks_buffer = io.BytesIO()
    detailed_buffer = io.BytesIO()

    with pd.ExcelWriter(marks_buffer, engine="openpyxl") as writer:
        marks_df.to_excel(
            writer,
            index=False,
            sheet_name="Marks"
        )

    with pd.ExcelWriter(detailed_buffer, engine="openpyxl") as writer:
        detailed_df.to_excel(
            writer,
            index=False,
            sheet_name="Detailed Marking"
        )

    st.download_button(
        "Download Marks Report",
        data=marks_buffer.getvalue(),
        file_name="cmath_marks_report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    st.download_button(
        "Download Detailed Marking Report",
        data=detailed_buffer.getvalue(),
        file_name="cmath_detailed_marking.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


# ----------------------------------------
# APPLICATION ENTRY POINT
# ----------------------------------------

if st.session_state.admin_logged_in:

    # Administrator is logged in.
    admin_dashboard()

elif st.session_state.logged_in:

    # Tutor is logged in.
    main_page()

else:

    # No user is logged in.
    login_page()