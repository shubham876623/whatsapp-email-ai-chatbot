import os
import redis
import openai
import requests
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from twilio.rest import Client
from dotenv import load_dotenv
from django.views.decorators.http import require_POST
from django.core.cache import cache

load_dotenv()

# Twilio Credentials
TWILIO_SID = os.getenv("TWILIO_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_WHATSAPP_NUMBER = os.getenv("TWILIO_WHATSAPP_NUMBER")

# Cal.com API Key
CAL_API_KEY = os.getenv("CAL_API_KEY")
CAL_BASE_URL = "https://api.cal.com/v1"

# OpenAI API Key
openai.api_key = os.getenv("OPENAI_API_KEY")

# Initialize Twilio Client
client = Client(TWILIO_SID, TWILIO_AUTH_TOKEN)

# Redis Client for session management
redis_client = redis.StrictRedis(host='localhost', port=6379, db=0, decode_responses=True)

def get_doctors():
    """Fetch list of doctors from Cal.com"""
    url = f"{CAL_BASE_URL}/availability"
    headers = {"Authorization": f"Bearer {CAL_API_KEY}"}
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.json()
    return []

def get_available_slots(doctor_username):
    """Fetch available time slots for a doctor from Cal.com"""
    url = f"{CAL_BASE_URL}/events/{doctor_username}/availability"
    headers = {"Authorization": f"Bearer {CAL_API_KEY}"}
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.json()
    return []

def book_appointment(doctor_username, user_name, user_phone, selected_slot):
    """Book an appointment via Cal.com"""
    url = f"{CAL_BASE_URL}/events/{doctor_username}/book"
    headers = {"Authorization": f"Bearer {CAL_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "name": user_name,
        "email": f"{user_phone}@cal.com",  # Dummy email format
        "start": selected_slot,
        "end": selected_slot
    }
    response = requests.post(url, headers=headers, json=payload)
    return response.status_code == 201

def detect_intent(user_message):
    """Use OpenAI to detect user intent."""
    prompt = f"""
    Classify the following message intent:
    "{user_message}"
    - If the user asks about available doctors, reply with "DOCTOR_AVAILABILITY".
    - If the user wants to book an appointment, reply with "BOOK_APPOINTMENT".
    - If the user confirms a booking, reply with "CONFIRM_BOOKING".
    - If the user greets, reply with "GREETING".
    - If it's unrelated, reply with "OTHER".
    """
    response = openai.ChatCompletion.create(
        model="gpt-4o",
        messages=[{"role": "system", "content": prompt}]
    )
    return response["choices"][0]["message"]["content"].strip().upper()

def send_whatsapp_message(to, body):
    """Send a WhatsApp message via Twilio API."""
    client.messages.create(
        from_=TWILIO_WHATSAPP_NUMBER,
        body=body,
        to=to
    )

@csrf_exempt
@require_POST
def whatsapp_reply(request):
    """Handle incoming WhatsApp messages dynamically."""
    user_message = request.POST.get("Body").strip()
    sender_number = request.POST.get("From")
    session_key = f"user:{sender_number}"
    user_intent = detect_intent(user_message)

    if user_intent == "GREETING":
        redis_client.delete(session_key)
        response_text = "Hello! Welcome to Hello Hospitals. How may I assist you today?"

    elif user_intent == "DOCTOR_AVAILABILITY":
        doctors_list = get_doctors()
        if doctors_list:
            doctor_names = ", ".join([doctor["username"] for doctor in doctors_list])
            response_text = f"Certainly! We have the following doctors available: {doctor_names}. Who would you prefer?"
        else:
            response_text = "Sorry, we couldn't retrieve doctor information at the moment."
    
    elif user_intent == "BOOK_APPOINTMENT":
        redis_client.hset(session_key, "booking_step", "choose_doctor")
        response_text = "Which doctor would you like to book an appointment with?"
    
    elif redis_client.hget(session_key, "booking_step") == "choose_doctor":
        available_slots = get_available_slots(user_message)
        if available_slots:
            redis_client.hset(session_key, "doctor", user_message)
            redis_client.hset(session_key, "booking_step", "choose_slot")
            slots = ", ".join(available_slots["available_times"])  # Assuming API returns a list
            response_text = f"{user_message} is available at: {slots}. Which slot would you prefer?"
        else:
            response_text = "Sorry, no slots are available for this doctor. Please choose another."
    
    elif redis_client.hget(session_key, "booking_step") == "choose_slot":
        doctor = redis_client.hget(session_key, "doctor")
        if book_appointment(doctor, "User", sender_number, user_message):
            redis_client.delete(session_key)
            response_text = f"Your appointment with {doctor} on {user_message} is confirmed. You will receive a confirmation message shortly."
        else:
            response_text = "Failed to book the appointment. Please try again."
    else:
        response_text = "I'm sorry, I didn't understand that. How may I assist you?"
    
    send_whatsapp_message(sender_number, response_text)
    return JsonResponse({"message": "Response sent"})
