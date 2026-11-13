"""Industry landing pages. Plain facts only: what the chat does today (web chat, collects requests, emails the owner)."""

_ALL = {
    "home-services": {
        "name": "Home services",
        "who": "plumbers, HVAC, electricians, roofers, cleaners and landscapers",
        "title": "After-hours chat receptionist for home service companies",
        "description": "A website chat that answers questions, collects the job details and emails them to you when a homeowner reaches out after hours. For Kansas plumbers, HVAC, electricians and other trades.",
        "headline": "The leak starts at 9 PM. Your chat can take the call details.",
        "lede": "Homeowners search when something breaks, which is often after you have closed. Circuit11 AI is a chat receptionist on your website. It answers from your information, tells people it is an AI, and collects the job details so you can call back first thing.",
        "business": "Prairie Plumbing",
        "chat": [
            ("you", "Our water heater is leaking. Can someone come tomorrow?"),
            ("bot", "I'm an AI assistant, so I can't schedule a visit, but I can pass this to the team right now. What's your name, phone number and address?"),
            ("you", "Dan, 316-555-0142, on Elm Street in Derby."),
            ("bot", "Thanks, Dan. I've sent this to the team. They reply during business hours (Mon to Fri, 7 AM to 5 PM)."),
        ],
        "collects": ["Name and best phone number", "Address or town", "What is wrong and how urgent it feels", "Photos or details you ask for, in words"],
        "answers": ["Which towns you serve", "What you do and do not work on", "Your hours and how fast you reply", "Whether you charge a trip fee, if you tell it so"],
        "flag": ["Price quotes", "Emergency or safety situations (it tells the customer to call you or 911 as you set)"],
        "faq": [("Can it dispatch a truck?", "No. It collects the request and emails you. You decide who goes and when."),
                ("What about emergencies?", "You tell it what counts as an emergency and what to say. It never promises a response time you did not give it.")],
    },
    "dental-medical": {
        "name": "Dental and medical practices",
        "who": "dental offices, clinics, chiropractors and other small practices",
        "title": "After-hours chat receptionist for dental and medical offices",
        "description": "A website chat for front-desk questions and appointment requests after hours. It answers from your office information and passes requests to your team. Not for medical details.",
        "headline": "Let new patients ask the front-desk questions after you close.",
        "lede": "Patients look up hours, insurance and new-patient info in the evening. Circuit11 AI answers those from your own office information and collects appointment requests for your team to follow up on. It is built for front-desk questions, not for health details.",
        "business": "Cottonwood Family Dental",
        "chat": [
            ("you", "Are you taking new patients? Do you take Delta Dental?"),
            ("bot", "I'm an AI assistant for the office. Yes, we're accepting new patients, and we accept Delta Dental PPO. Would you like to request an appointment?"),
            ("you", "Yes, Maria, 316-555-0188, mornings are best."),
            ("bot", "Thanks, Maria. I've passed your request to the front desk. They will call you when the office opens at 8 AM."),
        ],
        "collects": ["Name and phone number", "New or returning patient", "Preferred days and times", "Nothing about symptoms or health history"],
        "answers": ["Hours, location and parking", "Insurance you accept, as you list it", "New-patient steps and what to bring", "Which services the office offers"],
        "flag": ["Symptoms, medications and anything clinical", "Billing disputes and records requests"],
        "faq": [("Is it HIPAA compliant?", "We make no compliance claims. The assistant is set up to ask for contact details and an appointment preference only, and to send anything clinical to your staff. Your office should decide what is right for it, including any vendor agreements, before using any chat tool."),
                ("Does it give medical advice?", "No. Health topics are flagged and handed to a person.")],
    },
    "real-estate": {
        "name": "Real estate and property management",
        "who": "agents, brokerages, landlords and property managers",
        "title": "After-hours chat receptionist for real estate and property managers",
        "description": "A website chat that answers listing and rental questions and collects tour and maintenance requests after hours, then emails them to you. For Kansas agents and property managers.",
        "headline": "Buyers browse at night. Tenants report problems at night.",
        "lede": "A showing request or a leaking-ceiling report does not wait for office hours. Circuit11 AI answers from the listing and policy information you give it, and collects the request so you can respond in the morning.",
        "business": "Midtown Property Management",
        "chat": [
            ("you", "Is the 2 bedroom on Hillside still available? Do you allow cats?"),
            ("bot", "I'm an AI assistant. The 2 bedroom on Hillside is listed as available, and cats are allowed with a $300 pet deposit. Would you like the team to contact you about a tour?"),
            ("you", "Yes. Chris, 316-555-0119."),
            ("bot", "Thanks, Chris. I've sent your tour request to the office. They reply Monday to Friday, 9 AM to 5 PM."),
        ],
        "collects": ["Name, phone and email", "Which property or listing", "Tour request or maintenance issue", "Move-in timing"],
        "answers": ["Listings and availability, as you update them", "Pet, parking and application policies", "How to submit maintenance requests", "Office hours and contact paths"],
        "flag": ["Lease terms and legal questions", "Rent disputes and deposits", "Fair-housing sensitive questions"],
        "faq": [("Does it keep listings up to date?", "It knows what you tell it. You update its information when a listing changes."),
                ("Can it schedule tours?", "No. It collects the request and emails you.")],
    },
    "auto-repair": {
        "name": "Auto repair and detailing",
        "who": "repair shops, tire shops, detailers and body shops",
        "title": "After-hours chat receptionist for auto repair and detailing shops",
        "description": "A website chat that answers shop questions and collects vehicle and service requests after hours, then emails them to you. For Kansas repair shops and detailers.",
        "headline": "Car trouble gets searched for at night. Have the details waiting by morning.",
        "lede": "Customers look for a shop after the commute home, or when the check engine light comes on. Circuit11 AI answers from your shop information and collects the vehicle, the problem and a phone number, so your first call of the day is already a real job.",
        "business": "Riverside Auto Care",
        "chat": [
            ("you", "My check engine light is on. Do you do diagnostics, and how soon can you look at it?"),
            ("bot", "I'm an AI assistant. Yes, we do diagnostics. I can't book a time, but I can send the shop your details. What's the car's year and model, and your name and phone number?"),
            ("you", "2016 Silverado, Jess, 316-555-0163."),
            ("bot", "Thanks, Jess. I've passed this to the shop. They open at 7:30 AM and reply during the day."),
        ],
        "collects": ["Name and phone number", "Year, make and model", "What the car is doing", "Service wanted: repair, detail or quote"],
        "answers": ["Services you offer and ones you do not", "Hours, location and drop-off rules", "Whether you work on certain makes", "How you handle estimates, as you describe it"],
        "flag": ["Price quotes", "Warranty and repair disputes"],
        "faq": [("Can it give a repair price?", "Only a price you have given it. Otherwise it passes the request to you."),
                ("Can it book a drop-off?", "Not yet. It collects the request, and you confirm the time.")],
    },
}


# One pain point at a time: only home services is live. The others stay written but unpublished until it earns its keep.
LIVE = ("home-services",)
INDUSTRIES = {k: v for k, v in _ALL.items() if k in LIVE}
