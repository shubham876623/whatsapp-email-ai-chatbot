from flask import Flask, request
import openai
import os
import redis
import sendgrid
from sendgrid.helpers.mail import Mail
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY")
SENDER_EMAIL = os.getenv("SENDER_EMAIL")
sg = sendgrid.SendGridAPIClient(SENDGRID_API_KEY)

openai.api_key = os.getenv("OPENAI_API_KEY")

redis_client = redis.StrictRedis(host='localhost', port=6379, db=0, decode_responses=True)

AUTH_STEPS = ["last_4_digits", "dob", "last_name", "statement_period"]

CORRECT_AUTH_DETAILS = {
    "last_4_digits": "1234",
    "dob": "9.9.99",
    "last_name": None
}

def extract_latest_message_openai(email_text):
    """
    Extracts only the latest message from an email thread using OpenAI GPT-4o.
    """
    prompt = f"""
    You are given a raw email conversation thread. Your task is to extract ONLY the latest message written by the user.

    - Ignore any quoted replies from previous messages.
    - Remove email headers, system messages, and signatures.
    - Return ONLY the latest message as clean text.

    Email Thread:
    {email_text}

    Provide only the extracted latest message.
    """

    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )

    latest_message = response["choices"][0]["message"]["content"].strip()
    return latest_message


def detect_language(user_message):
    """Detect the user's language using GPT-4o."""
    prompt = f'Identify the language of this text: "{user_message}". Respond with only the language name.'
    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )
    return response["choices"][0]["message"]["content"].strip()
def detect_requested_language(user_message):
    """Extract the language name from the user's message if they request a change."""
    
    prompt = f"""
    The user sent the following message requesting a language change:
    "{user_message}"

    Identify the new language they want to use. Respond with only the language name (e.g., Spanish, French, Telugu, English, Hindi).
    If the message is unclear, respond with "UNKNOWN".
    """

    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )

    return response["choices"][0]["message"]["content"].strip()


def translate_text(text, target_language):
    """Translate text dynamically using GPT-4o."""
    if not text.strip():
        return "There is no text to translate. Please provide the text you want translated."

    if target_language.lower() in ["english", "en"]:
        return text  

    prompt = f'Translate the following text into {target_language}: "{text}"'

    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )

    return response["choices"][0]["message"]["content"].strip()



def detect_intent(user_message):
    """Detect user intent using GPT-4o with more structured output."""
    prompt = f"""
    Classify the intent of this message: "{user_message}"

    Return ONLY one of these:
    - "STATEMENT" → If the user requests a bank statement.
    - "GREETING" → If the user sends a greeting.
    - "LANGUAGE_CHANGE" → If the user asks to change language.
    - "OTHER" → If it doesn't fit any of the above.

    Your response should be ONLY the category name.
    """
    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )
    intent = response["choices"][0]["message"]["content"].strip().upper()
    return intent


def send_reply_email(to_email, original_subject, reply_body):
    """Send a reply email."""
    email = Mail(
        from_email=SENDER_EMAIL,
        to_emails=to_email,
        subject=f"Re: {original_subject}",
        plain_text_content=reply_body
    )
    sg.send(email)

@app.route("/email_bot", methods=["POST"])
def email_bot():
    """Handle incoming emails dynamically and respond accordingly."""
    user_email = request.form.get("from")
    original_subject = request.form.get("subject")
    
    raw_email_text = request.form
    user_message = extract_latest_message_openai(raw_email_text)
    
    print("Extracted User Message:", user_message)

    user_intent = detect_intent(user_message)
    
    session_key = f"user:{user_email}"
    auth_step = redis_client.hget(session_key, "auth_step")

    # GREETING INTENT: Start the conversation correctly
    if user_intent == "GREETING":
        redis_client.delete(session_key)  
        response_text = "Hello! Welcome to Hello Bank. How may I assist you today?"
        send_reply_email(user_email, original_subject, response_text)
        return "Reply Sent", 200

    # LANGUAGE CHANGE INTENT
    if user_intent == "LANGUAGE_CHANGE":
        new_language = detect_requested_language(user_message)
        if new_language == "UNKNOWN":
            response_text = "I'm sorry, I couldn't understand the language you requested. Can you please specify the language?"
        else:
            redis_client.hset(session_key, "language", new_language)
            if auth_step:
                previous_question = f"Could you please provide your {auth_step.replace('_', ' ')}?"
                translated_question = translate_text(previous_question, new_language)
                response_text = translate_text(f"Yes, we can continue in {new_language}. {translated_question}", new_language)
            else:
                response_text = translate_text(f"Yes, we can continue in {new_language}. How may I assist you?", new_language)

        send_reply_email(user_email, original_subject, response_text)
        return "Reply Sent", 200

    # If no session, check if user is requesting a statement
    if not auth_step:
        if user_intent == "STATEMENT":
            user_language = detect_language(user_message)
            redis_client.hset(session_key, "language", user_language)
            redis_client.hset(session_key, "auth_step", AUTH_STEPS[0])  
            response_text = translate_text("To proceed, please provide the last 4 digits of your account number.", user_language)
        else:
            user_language = detect_language(user_message)
            response_text = translate_text("I'm happy to assist you. Please specify your request.", user_language)

    else:
        user_language = redis_client.hget(session_key, "language")
        expected_value = CORRECT_AUTH_DETAILS.get(auth_step)

        if expected_value and user_message.strip() != expected_value:
            response_text = translate_text(f"I'm sorry, the details you provided are incorrect. Please try again. {auth_step.replace('_', ' ')}?", user_language)
        else:
            redis_client.hset(session_key, auth_step, user_message)
            auth_step_index = AUTH_STEPS.index(auth_step)
            next_step = AUTH_STEPS[auth_step_index + 1] if auth_step_index + 1 < len(AUTH_STEPS) else None

            if next_step:
                redis_client.hset(session_key, "auth_step", next_step)
                response_text = translate_text(f"Thank you. Now, could you please provide your {next_step.replace('_', ' ')}?", user_language)
            else:
                redis_client.delete(session_key)
                response_text = translate_text(f"To confirm, you are requesting a bank statement for {user_message}. We will send it to your registered email. Is there anything else I can help you with?", user_language)

    send_reply_email(user_email, original_subject, response_text)
    return "Reply Sent", 200



if __name__ == "__main__":
    app.run(host="0.0.0.0",port=5000, debug=True)
