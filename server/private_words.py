"""Words that mark an email as private (health, money, family estate).
Emails and edits matching these are kept out of what Claude sees."""
import re

PRIVATE = re.compile(
    r"\b(therap(y|ist|ists)|prescriptions?|pharmacy|medications?|diagnos\w*|doctors?|physicians?|"
    r"dermatolog\w*|surgery|surgeon|hospital|clinic|medical|health insurance|copay|deductible|"
    r"psychiatr\w*|counsel(ing|or)|dentist|MRI|biopsy|"
    r"IRA|RMD|401\(?k\)?|roth|brokerage|tax return|taxes|W-?2|1099|(?<!real )estate|probate|executor|"
    r"inheritance|beneficiar(y|ies)|trustee|social security|SSN|routing number|account number|"
    r"net worth|salary|compensation|passport|driver'?s license|"
    r"tax|1099\w*|funeral|memorial|obit\w*|condolences?|passed away|"
    r"hospice|patients?|prior authorization|"
    r"dental|x-?rays?|consents?|chiropract\w*|insurance claim|process your claim|"
    r"offer letter|termination|severance|benefits enrollment|\$\d{2,3}k|"
    r"investors?|investments?|ETFs?|payment confirmation|"
    r"date of birth|DOB|personal details)\b",
    re.I,
)
