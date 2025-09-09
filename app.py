import os
import json
from datetime import datetime
from flask import Flask, request, jsonify
from twilio.rest import Client as TwilioClient
from twilio.twiml.voice_response import VoiceResponse, Gather
import requests
from dotenv import load_dotenv
import re

load_dotenv()

app = Flask(__name__)

twilio_client = TwilioClient(
    os.getenv('TWILIO_ACCOUNT_SID'),
    os.getenv('TWILIO_AUTH_TOKEN')
)

conversations = {}

class ConversationState:
    GREETING = "greeting"
    QUALIFYING = "qualifying" 
    PRESENTING = "presenting"
    CLOSING = "closing"
    COMPLETE = "complete"
    ENDING = "ending"

class SalesAgent:
    def __init__(self):
        self.groq_api_key = os.getenv('GROQ_API_KEY')
        self.hubspot_token = os.getenv('HUBSPOT_ACCESS_TOKEN')
        
    def get_groq_response(self, conversation_history, current_state, user_input):
        system_prompt = f"""You are a medical sales rep selling syringes to doctors. Current state: {current_state}

Goals:
- Be brief and professional (max 15 words per response)
- Ask ONE qualifying question at a time
- Present syringe benefits quickly
- End call if doctor shows no interest

Product: Premium sterile syringes (1ml-10ml), latex-free, competitive pricing, Pakistan delivery

Rules:
- Keep responses under 15 words
- If doctor says "no" or "not interested" - politely end call
- Listen for buying signals
- Be conversational, not pushy

Doctor said: "{user_input}"
"""

        try:
            response = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.groq_api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": "whisper-large-v3-turbo",
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_input}
                    ],
                    "max_tokens": 50,
                    "temperature": 0.7
                },
                timeout=8
            )
            
            if response.status_code == 200:
                result = response.json()
                return result['choices'][0]['message']['content'].strip()
            else:
                return self.get_fallback_response(current_state, user_input)
                
        except Exception as e:
            print(f"Groq API Error: {e}")
            return self.get_fallback_response(current_state, user_input)
    
    def get_fallback_response(self, state, user_input):
        user_input_lower = user_input.lower()
        
        if state == ConversationState.GREETING:
            if "yes" in user_input_lower:
                return "Great! Do you buy syringes for your practice?"
            else:
                return "Hi! Calling about medical syringes. Are you the doctor?"
                
        elif state == ConversationState.QUALIFYING:
            if "yes" in user_input_lower:
                return "What type of practice? How many syringes monthly?"
            elif any(word in user_input_lower for word in ['no', 'not interested', 'busy']):
                return "No problem. Thanks for your time!"
            else:
                return "Do you currently purchase syringes?"
                
        elif state == ConversationState.PRESENTING:
            if any(word in user_input_lower for word in ['interested', 'pricing']):
                return "Premium quality, bulk discounts available. Want pricing info?"
            elif any(word in user_input_lower for word in ['no', 'not interested']):
                return "Thanks for your time. Have a good day!"
            else:
                return "Latex-free syringes, fast delivery. Interested?"
                
        elif state == ConversationState.CLOSING:
            return "Can I get your practice name and email for pricing?"
        
        elif state == ConversationState.ENDING:
            return "Thank you for your time. Goodbye!"
            
        return "Thanks for your time. Have a great day!"
    
    def save_to_hubspot(self, lead_data):
        try:
            url = "https://api.hubapi.com/crm/v3/objects/contacts"
            headers = {
                "Authorization": f"Bearer {self.hubspot_token}",
                "Content-Type": "application/json"
            }
            
            name = lead_data.get('name', 'Unknown Doctor')
            name_parts = name.split() if name else ['Unknown', 'Doctor']
            
            contact_data = {
                "properties": {
                    "firstname": name_parts[0],
                    "lastname": name_parts[-1] if len(name_parts) > 1 else 'Doctor',
                    "phone": lead_data.get('phone', ''),
                    "company": lead_data.get('practice_name', ''),
                    "jobtitle": "Doctor",
                }
            }
            
            response = requests.post(url, headers=headers, json=contact_data)
            
            if response.status_code == 201:
                print("Lead saved to HubSpot successfully!")
                return True
            else:
                print(f"HubSpot Error: {response.status_code} - {response.text}")
                return False
                
        except Exception as e:
            print(f"Error saving to HubSpot: {e}")
            return False

sales_agent = SalesAgent()

def extract_lead_info(conversation):
    lead_data = conversation['lead_data'].copy()
    
    for exchange in conversation['history']:
        doctor_input = exchange.get('doctor', '').lower()
        
        practice_keywords = ['clinic', 'hospital', 'practice', 'center', 'medical']
        if any(keyword in doctor_input for keyword in practice_keywords):
            practice_match = re.search(r'([a-zA-Z\s]+(?:clinic|hospital|practice|center|medical)[a-zA-Z\s]*)', doctor_input, re.IGNORECASE)
            if practice_match:
                lead_data['practice_name'] = practice_match.group(1).strip().title()
        
        name_indicators = ['i am', 'this is', 'my name is', "i'm", 'doctor']
        for indicator in name_indicators:
            if indicator in doctor_input:
                name_part = doctor_input.split(indicator)[-1].strip()
                potential_name = ' '.join(name_part.split()[:2])
                if len(potential_name) > 2:
                    lead_data['name'] = potential_name.title()
    
    return lead_data

def should_end_call(user_input):
    negative_responses = ['no', 'not interested', 'busy', 'stop calling', 'remove me', 'don\'t call', 'not buying', 'hang up']
    return any(phrase in user_input.lower() for phrase in negative_responses)

def update_conversation_state(conversation, user_input):
    user_input_lower = user_input.lower()
    current_state = conversation['state']
    
    if should_end_call(user_input):
        conversation['state'] = ConversationState.ENDING
        return
    
    if current_state == ConversationState.GREETING:
        if "yes" in user_input_lower:
            conversation['state'] = ConversationState.QUALIFYING
    
    elif current_state == ConversationState.QUALIFYING:
        if any(word in user_input_lower for word in ['yes', 'purchase', 'buy', 'need']):
            conversation['state'] = ConversationState.PRESENTING
    
    elif current_state == ConversationState.PRESENTING:
        if any(word in user_input_lower for word in ['interested', 'yes', 'pricing']):
            conversation['state'] = ConversationState.CLOSING
    
    elif current_state == ConversationState.CLOSING:
        if "@" in user_input or any(word in user_input_lower for word in ['email', 'contact']):
            conversation['state'] = ConversationState.COMPLETE

@app.route('/webhook/voice', methods=['POST'])
def handle_voice_call():
    response = VoiceResponse()
    
    call_sid = request.form.get('CallSid')
    from_number = request.form.get('From')
    speech_result = request.form.get('SpeechResult', '')
    call_status = request.form.get('CallStatus', '')
    
    if call_sid not in conversations:
        conversations[call_sid] = {
            'state': ConversationState.GREETING,
            'history': [],
            'lead_data': {'phone': from_number},
            'start_time': datetime.now(),
            'saved_to_hubspot': False
        }
    
    conversation = conversations[call_sid]
    
    if call_status in ['completed', 'busy', 'no-answer', 'failed']:
        if not conversation.get('saved_to_hubspot', False):
            lead_info = extract_lead_info(conversation)
            if sales_agent.save_to_hubspot(lead_info):
                conversation['saved_to_hubspot'] = True
        return str(response)
    
    if not speech_result and conversation['state'] == ConversationState.GREETING:
        ai_response = "Hi! This is Sarah from MedSupply. Are you the doctor?"
    else:
        update_conversation_state(conversation, speech_result)
        
        if conversation['state'] == ConversationState.ENDING:
            ai_response = "Thanks for your time. Have a great day!"
            
            if not conversation.get('saved_to_hubspot', False):
                lead_info = extract_lead_info(conversation)
                if sales_agent.save_to_hubspot(lead_info):
                    conversation['saved_to_hubspot'] = True
            
            response.say(ai_response, voice='alice')
            response.hangup()
            return str(response)
        
        ai_response = sales_agent.get_groq_response(
            conversation['history'], 
            conversation['state'], 
            speech_result
        )
        
        conversation['history'].append({
            'doctor': speech_result,
            'agent': ai_response,
            'timestamp': datetime.now().isoformat(),
            'state': conversation['state']
        })
        
        if (conversation['state'] in [ConversationState.CLOSING, ConversationState.COMPLETE] and
            not conversation.get('saved_to_hubspot', False)):
            
            lead_info = extract_lead_info(conversation)
            if sales_agent.save_to_hubspot(lead_info):
                conversation['saved_to_hubspot'] = True
    
    if "thank you" in ai_response.lower() or "goodbye" in ai_response.lower():
        response.say(ai_response, voice='alice')
        response.hangup()
        return str(response)
    
    gather = Gather(
        input='speech',
        timeout=8,
        speech_timeout='auto',
        action='/webhook/voice',
        method='POST'
    )
    gather.say(ai_response, voice='alice')
    response.append(gather)
    
    response.say("Thanks for your time!")
    response.hangup()
    
    return str(response)

@app.route('/start_call', methods=['POST'])
def start_outbound_call():
    data = request.json
    doctor_phone = data.get('phone_number')
    
    if not doctor_phone:
        return jsonify({'error': 'Phone number required'}), 400
    
    webhook_base_url = os.getenv('WEBHOOK_BASE_URL', 'https://45d40c15dbca.ngrok-free.app')
    
    try:
        call = twilio_client.calls.create(
            to=doctor_phone,
            from_=os.getenv('TWILIO_PHONE_NUMBER'),
            url=webhook_base_url + '/webhook/voice',
            method='POST',
            status_callback=webhook_base_url + '/webhook/voice',
            status_callback_event=['completed', 'busy', 'no-answer', 'failed']
        )
        
        return jsonify({
            'success': True,
            'call_sid': call.sid,
            'message': f'Call initiated to {doctor_phone}'
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/save_lead', methods=['POST'])
def save_qualified_lead():
    data = request.json
    
    lead_data = {
        'name': data.get('name'),
        'phone': data.get('phone'),
        'practice_name': data.get('practice_name')
    }
    
    success = sales_agent.save_to_hubspot(lead_data)
    
    if success:
        return jsonify({'message': 'Lead saved to HubSpot successfully'})
    else:
        return jsonify({'error': 'Failed to save lead'}), 500

@app.route('/conversations', methods=['GET'])
def get_conversations():
    return jsonify({
        'active_conversations': len(conversations),
        'conversations': conversations
    })

@app.route('/test_groq', methods=['POST'])
def test_groq_api():
    test_input = request.json.get('input', 'Hello')
    
    response_text = sales_agent.get_groq_response(
        [], 
        ConversationState.GREETING, 
        test_input
    )
    
    return jsonify({
        'input': test_input,
        'response': response_text
    })

@app.route('/')
def home():
    return """
    <h1>Agentic Sales Agent</h1>
    <p>Short & Sweet Syringe Sales AI Agent!</p>
    <p>Webhook endpoint: /webhook/voice</p>
    <p>Start call: POST to /start_call with {"phone_number": "+92xxxxxxxxxx"}</p>
    <p>Test Groq: POST to /test_groq with {"input": "test message"}</p>
    """

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(debug=False, host='0.0.0.0', port=port)