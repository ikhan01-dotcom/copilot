"""Offline interview cards and compact recall points for the overlay."""
import re
from practice_bank import CUES

POINTS = {
    "intro": "Background|Technical focus|Relevant example",
    "strengths": "Reproduce issue|Isolate cause|Verify fix",
}

CARDS = {
    "watchdog": (
        "Independent timer|Healthy tasks → refresh|Timeout → reset|Log reset cause",
        "A watchdog timer helps a system recover when the firmware stops responding. I refresh it only after critical tasks report progress. If the software hangs, the timer expires and resets the controller. On startup I check the reset cause to diagnose recurring faults.",
        "Watchdog timer firmware hang hone par system ko recover karne mein help karta hai. Main timer tabhi refresh karta hoon jab critical tasks progress dikha rahe hon. Agar software hang ho jaaye toh timeout par controller reset hota hai. Restart ke baad main reset cause check karta hoon."),
    "i2c pull-ups": (
        "Open-drain SDA + SCL|Devices pull low|Resistors restore high|RC rise time",
        "I2C uses open-drain outputs. Devices pull SDA and SCL low or release them. Pull-up resistors bring each released line back high so multiple devices can share the bus. I choose the resistance based on bus capacitance, the required rise time and the current each device can sink.",
        "I2C mein SDA aur SCL open-drain lines hain. Devices line ko low kheench sakte hain ya release kar sakte hain. Release hone par pull-up resistor line ko high karta hai. Resistance choose karte waqt main bus capacitance, rise time aur device ki current sinking limit check karta hoon."),
    "i2c": (
        "SDA data · SCL clock|Pull-ups|Address → ACK|Sensor readings",
        "I2C is a synchronous two-wire bus. SDA carries data and SCL carries the clock. Both lines use pull-ups. The controller sends a start condition and a device address, then checks for acknowledgement before transferring data.",
        "I2C ek synchronous two-wire bus hai. SDA se data aur SCL se clock jaati hai. Dono lines par pull-ups hote hain. Controller start condition ke baad device address bhejta hai aur ACK check karta hai."),
    "spi": (
        "SCLK + chip select|MOSI → device|MISO → controller|Full duplex",
        "SPI is a synchronous serial interface. The controller selects a peripheral with chip select and supplies the clock. MOSI carries outgoing data and MISO returns data at the same time. I would use SPI for a high-speed peripheral such as a flash memory chip.",
        "SPI ek synchronous serial interface hai. Controller chip select se peripheral choose karta hai aur SCLK par clock deta hai. MOSI se data jaata hai aur MISO se usi waqt wapas aa sakta hai. High-speed flash memory ke liye main SPI choose karunga."),
    "uart": (
        "TX ↔ RX|Shared baud rate|Start → data → stop|Optional parity",
        "UART transfers serial data without a shared clock. I connect each transmitter to the other receiver and configure matching baud rates and frame settings. A start bit marks the frame, followed by data, optional parity and stop bits. It is useful for a simple debug console.",
        "UART mein separate clock line nahi hoti. Main ek device ka TX doosre ke RX se connect karta hoon aur dono ka baud rate aur frame settings match karta hoon. Start bit ke baad data, optional parity aur stop bits aate hain. Debug console ke liye yeh useful hai."),
    "pwm": (
        "Fixed period|Duty = on / period|50% → half on|Motor speed",
        "PWM controls average power by switching a signal on and off. Duty cycle is the fraction of each period spent on. At 50 percent duty the output is high for half the period. A hardware timer can generate PWM for motor control.",
        "PWM mein signal ko on aur off karke average power control karte hain. Duty cycle ka matlab hai ek period mein signal kitni der high hai. 50 percent par signal aadhe time high hota hai. Hardware timer se motor driver ko PWM de sakte hain."),
    "adc": (
        "Sample → quantize|Reference voltage|N bits → 2^N codes|10 bits → 1024",
        "An ADC converts an analog input into a digital code. It samples the voltage and quantizes it relative to a reference. A 10-bit ADC has 1024 possible codes. I would check the reference, sampling rate and input range before converting the reading back into a physical quantity.",
        "ADC analog voltage ko digital code mein convert karta hai. Yeh input sample karke reference ke hisaab se quantize karta hai. 10-bit ADC mein 1024 possible codes hote hain. Reading ko physical units mein badalne se pehle main reference, sampling rate aur input range check karunga."),
    "dma": (
        "Peripheral ↔ RAM|CPU configures|Block transfer|Completion interrupt",
        "DMA lets a controller transfer data between memory and a peripheral without the CPU copying each sample. I configure the source, destination and transfer length. The CPU can do other work until a completion interrupt signals that the buffer is ready, for example after collecting ADC samples.",
        "DMA se peripheral aur memory ke beech data transfer hota hai. CPU ko har sample copy nahi karna padta. Main source, destination aur transfer length configure karta hoon. ADC samples ka buffer bharne par completion interrupt milta hai aur tab CPU data process kar sakta hai."),
    "volatile": (
        "Compiler visibility|ISR flag|Hardware register|No atomicity",
        "In C, volatile tells the compiler that a value can change outside normal program flow. I use it for hardware registers and flags updated by an interrupt. It preserves accesses but does not make a read-modify-write operation atomic. For shared updates I would use an appropriate synchronization mechanism.",
        "C mein volatile compiler ko batata hai ki value normal program flow ke bahar bhi change ho sakti hai. Main ise hardware registers aur ISR flags ke liye use karta hoon. Yeh access preserve karta hai, lekin operation atomic nahi banata. Shared updates ke liye alag synchronization chahiye."),
}

def card_key(question):
    q = re.sub(r'[?!.,]+$', '', question.lower().strip())
    if re.fullmatch(r'(?:what (?:is|are) |why (?:does i2c (?:need|use)|do we (?:need|use)) |why )?(?:i2c )?pull[ -]?ups?(?: resistors?)?(?: (?:in|on|for) i2c)?', q) and 'i2c' in q:
        return "i2c pull-ups"
    q = re.sub(r'^(?:please |can you |could you )?(?:what is |explain |tell me about |how does |define )?(?:the |an? )?', '', q)
    if re.fullmatch(r'(?:watchdog(?: timer)?|wdt)(?: used for| work)?', q):
        return 'watchdog'
    q = re.sub(r' (?:work|protocol|keyword|kya hai|kaise kaam karta hai)$', '', q)
    key = q.replace(' ', '').replace('-', '')
    return key if key in CARDS else None

def recall_points(answer, topics):
    first = re.split(r'\n+Hinglish:', answer, maxsplit=1)[0].removeprefix('English:').strip()
    if first in CUES:
        return CUES[first]
    for key, (points, english, hinglish) in CARDS.items():
        if first in (english, hinglish):
            return points.split('|')
    for item in topics:
        if item.get('id') in POINTS and first in (item.get('answer'), item.get('answer_hinglish')):
            return POINTS[item['id']].split('|')
    # Prefer short, contiguous technical phrases, keeping numbers and negation.
    skip = set("i my me the an a is are of to and it for as by in from with this that would will we use used using first then also can on at so be or how do explain give mention check main maine mera meri mere hai hain hoon aur par se ka ke ki ko mein liye karta karte apne ek yeh tha thi hota hote karke kar".split())
    result = []
    for clause in re.split(r'[.!?।,;\n](?!\d)|\s+(?:and|aur|then|phir|but|lekin)\s+', first):
        words = re.findall(r'[\w]+(?:[./%+-][\w]+)*%?', clause)
        candidates = []
        for start in range(len(words)):
            if words[start].lower() in skip:
                continue
            span = words[start:start+4]
            while span and span[-1].lower() in skip:
                span.pop()
            score = sum(3 if any(c.isdigit() for c in w) or w[1:] != w[1:].lower() else
                        2 if w.lower() in ('not','no','never','nahi','without') else
                        -1 if w.lower() in skip else 1 for w in span)
            if span and len(' '.join(span)) <= 32:
                candidates.append((score, -start, ' '.join(span)))
        if candidates:
            cue = max(candidates)[2]
            if cue.casefold() not in {x.casefold() for x in result}:
                result.append(cue)
        if len(result) == 4:
            break
    return result
