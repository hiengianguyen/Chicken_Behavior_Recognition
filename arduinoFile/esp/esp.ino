#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <DHT.h>
#include <ArduinoJson.h>
#include <ESP32Servo.h>
#include <WebServer.h>

WebServer server(80);

// Điền Wi-Fi; không dùng mật khẩu thật.
const char* ssid = "Hien Hau";
const char* password = "123456789";
// Flask phải chạy cùng mạng LAN, cổng 5000.
const char* serverName = "http://192.168.1.141:5000/api/sensor";

// GPIO mặc định ESP32 DevKit.
#define DHTPIN 4
#define DHTTYPE DHT11
#define FAN_PWM_PIN 25
#define FAN_MOSFET_RELAY_PIN 32
#define RELAY_PIN_DEN 26
#define HEATER_PWM_PIN 27
#define HEATER_MOSFET_RELAY_PIN 33
#define RELAY_PIN_MIST 14
#define MOTOR_PIN 13
#define WINDOW_SERVO_PIN 18
#define FLAME_SENSOR_PIN 19
#define BUZZER_PIN 23

// GPIO34 chỉ đọc tín hiệu analog.
const int GAS_PIN = 34;
const int WINDOW_SERVO_CLOSED_ANGLE = 0;
const int WINDOW_SERVO_OPEN_ANGLE = 90;
const int WINDOW_SERVO_MIN_PULSE_US = 500;
const int WINDOW_SERVO_MAX_PULSE_US = 2400;
const unsigned long SENSOR_INTERVAL_MS = 2000;
const unsigned long WIFI_RECONNECT_INTERVAL_MS = 10000;
const unsigned long FIRE_ALARM_DURATION_MS = 10000;
const bool FLAME_SENSOR_ACTIVE_LOW = true;

int windowTargetPercent = 0;
bool fireAlarmSilenced = false;
bool fireDetectedCurrent = false;
bool buzzerSounding = false;
bool fireAlarmTimerActive = false;
bool fireAlarmActive = false;
unsigned long lastSensorReadMs = 0;
unsigned long lastWiFiAttemptMs = 0;
unsigned long fireAlarmStartedMs = 0;

DHT dht(DHTPIN, DHTTYPE);
Servo windowServo;

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(50);
  dht.begin();

  analogWriteResolution(FAN_PWM_PIN, 8);
  analogWriteResolution(HEATER_PWM_PIN, 8);
  analogReadResolution(12);
  analogSetPinAttenuation(GAS_PIN, ADC_11db);

  pinMode(FAN_PWM_PIN, OUTPUT);
  pinMode(FAN_MOSFET_RELAY_PIN, OUTPUT);
  pinMode(RELAY_PIN_DEN, OUTPUT);
  pinMode(HEATER_PWM_PIN, OUTPUT);
  pinMode(HEATER_MOSFET_RELAY_PIN, OUTPUT);
  pinMode(RELAY_PIN_MIST, OUTPUT);
  pinMode(MOTOR_PIN, OUTPUT);
  pinMode(FLAME_SENSOR_PIN, INPUT_PULLUP);
  pinMode(BUZZER_PIN, OUTPUT);

  // Gắn servo trước khi analogWrite cấp kênh LEDC cho quạt/sưởi.
  windowServo.setPeriodHertz(50);
  int servoChannel = windowServo.attach(
      WINDOW_SERVO_PIN,
      WINDOW_SERVO_MIN_PULSE_US,
      WINDOW_SERVO_MAX_PULSE_US);
  Serial.printf(
      "Window servo GPIO %d attached=%s channel=%d\n",
      WINDOW_SERVO_PIN,
      windowServo.attached() ? "yes" : "no",
      servoChannel);
  if (!windowServo.attached()) {
    Serial.println("ERROR: Servo attach failed; check GPIO and ESP32Servo.");
  } else {
    writeWindowServoAngle(windowTargetPercent);
  }

  analogWrite(FAN_PWM_PIN, 0);
  digitalWrite(FAN_MOSFET_RELAY_PIN, LOW);
  digitalWrite(RELAY_PIN_DEN, LOW);
  analogWrite(HEATER_PWM_PIN, 0);
  digitalWrite(HEATER_MOSFET_RELAY_PIN, LOW);
  digitalWrite(RELAY_PIN_MIST, LOW);
  digitalWrite(MOTOR_PIN, LOW);
  digitalWrite(BUZZER_PIN, LOW);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  Serial.print("Connecting to Wi-Fi");
  unsigned long wifiWaitStartedMs = millis();
  while (WiFi.status() != WL_CONNECTED &&
         millis() - wifiWaitStartedMs < 15000) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("\nWi-Fi connected; ESP32 IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("\nWi-Fi not connected yet; retrying in loop.");
  }

  server.on("/control", HTTP_POST, handleControl);
  server.begin();
  Serial.println("Control server listening on port 80.");
}

void loop() {
  unsigned long now = millis();
  server.handleClient();
  updateFireAlarmState();

  if (now - lastSensorReadMs >= SENSOR_INTERVAL_MS) {
    lastSensorReadMs = now;
    if (WiFi.status() == WL_CONNECTED) {
      sendData();
    } else if (now - lastWiFiAttemptMs >= WIFI_RECONNECT_INTERVAL_MS) {
      reconnectWiFi();
    }
  }
}

void sendData() {
  updateFireAlarmState();

  float humidity = dht.readHumidity();
  float temperature = dht.readTemperature();
  int gasValue = (analogRead(GAS_PIN) * 1023L) / 4095L;

  StaticJsonDocument<256> doc;
  if (!isnan(temperature)) {
    doc["temperature"] = temperature;
  }
  if (!isnan(humidity)) {
    doc["humidity"] = humidity;
  }
  doc["gas"] = gasValue;
  doc["fire_detected"] = fireDetectedCurrent;
  doc["fire_alarm_silenced"] = fireAlarmSilenced;
  doc["fire_alarm_active"] = fireAlarmActive;

  String json;
  serializeJson(doc, json);
  Serial.printf(
      "DHT11 sample: temperature=%s C, humidity=%s%%\n",
      isnan(temperature) ? "invalid" : String(temperature, 1).c_str(),
      isnan(humidity) ? "invalid" : String(humidity, 1).c_str());

  HTTPClient http;
  http.setTimeout(3000);
  if (!http.begin(serverName)) {
    Serial.println("Could not initialize HTTP connection to Flask.");
    return;
  }
  http.addHeader("Content-Type", "application/json");
  int responseCode = http.POST(json);
  if (responseCode > 0) {
    Serial.print("Sensor POST HTTP ");
    Serial.println(responseCode);
    String responseBody = http.getString();
    if (responseBody.length() > 0) {
      Serial.print("Flask response: ");
      Serial.println(responseBody);
    }
  } else {
    Serial.print("Sensor POST failed: ");
    Serial.println(http.errorToString(responseCode));
  }
  http.end();
}

void handleControl() {
  StaticJsonDocument<200> doc;
  DeserializationError error = deserializeJson(doc, server.arg("plain"));
  if (error) {
    server.send(400, "application/json", "{\"error\":\"invalid_json\"}");
    return;
  }
  if (!doc["device"].is<const char*>() || !doc["active"].is<bool>()) {
    server.send(400, "application/json", "{\"error\":\"invalid_command\"}");
    return;
  }

  String device = doc["device"].as<String>();
  bool active = doc["active"].as<bool>();
  int power = doc["power"] | (active ? 100 : 0);
  if (power < 0 || power > 100) {
    server.send(400, "application/json", "{\"error\":\"invalid_power\"}");
    return;
  }
  if (device == "window" && !windowServo.attached()) {
    server.send(503, "application/json", "{\"error\":\"servo_not_attached\"}");
    return;
  }
  Serial.printf(
      "Control command: device=%s active=%s power=%d\n",
      device.c_str(),
      active ? "true" : "false",
      power);
  if (!configDevices(device, active, power)) {
    server.send(404, "application/json", "{\"error\":\"unknown_device\"}");
    return;
  }

  Serial.print("Applied Wi-Fi command: ");
  Serial.println(device);
  server.send(200, "application/json", "{\"status\":\"ok\"}");
}

bool configDevices(String device, bool active, int power) {
  int outputPwm = map(constrain(power, 0, 100), 0, 100, 0, 255);

  if (device == "fan") {
    analogWrite(FAN_PWM_PIN, active ? outputPwm : 0);
  } else if (device == "fan_relay") {
    digitalWrite(FAN_MOSFET_RELAY_PIN, active ? HIGH : LOW);
  } else if (device == "light") {
    digitalWrite(RELAY_PIN_DEN, active ? HIGH : LOW);
  } else if (device == "heater") {
    analogWrite(HEATER_PWM_PIN, active ? outputPwm : 0);
  } else if (device == "heater_relay") {
    digitalWrite(HEATER_MOSFET_RELAY_PIN, active ? HIGH : LOW);
  } else if (device == "mist") {
    digitalWrite(RELAY_PIN_MIST, active ? HIGH : LOW);
  } else if (device == "feed") {
    digitalWrite(MOTOR_PIN, active ? HIGH : LOW);
  } else if (device == "window") {
    moveWindowToPercent(active ? power : 0);
  } else if (device == "fire_alarm") {
    fireAlarmSilenced = !active;
    updateFireAlarmState();
  } else {
    return false;
  }

  return true;
}

void updateFireAlarmState() {
  unsigned long now = millis();
  bool fireDetected =
      digitalRead(FLAME_SENSOR_PIN) == (FLAME_SENSOR_ACTIVE_LOW ? LOW : HIGH);

  if (fireDetected && !fireDetectedCurrent && !fireAlarmTimerActive) {
    fireAlarmSilenced = false;
    fireAlarmStartedMs = now;
    fireAlarmTimerActive = true;
  }
  fireDetectedCurrent = fireDetected;

  if (fireAlarmTimerActive &&
      now - fireAlarmStartedMs >= FIRE_ALARM_DURATION_MS) {
    fireAlarmTimerActive = false;
  }

  fireAlarmActive = fireAlarmTimerActive && !fireAlarmSilenced;
  bool shouldSound = fireAlarmActive;
  if (shouldSound == buzzerSounding) {
    return;
  }
  digitalWrite(BUZZER_PIN, shouldSound ? HIGH : LOW);
  buzzerSounding = shouldSound;
}

void moveWindowToPercent(int targetPercent) {
  windowTargetPercent = constrain(targetPercent, 0, 100);
  writeWindowServoAngle(windowTargetPercent);
}

void writeWindowServoAngle(int percent) {
  int angle = map(
      percent,
      0,
      100,
      WINDOW_SERVO_CLOSED_ANGLE,
      WINDOW_SERVO_OPEN_ANGLE);
  int pulseWidthUs = map(
      angle,
      0,
      180,
      WINDOW_SERVO_MIN_PULSE_US,
      WINDOW_SERVO_MAX_PULSE_US);
  if (!windowServo.attached()) {
    Serial.println("ERROR: Window servo is not attached.");
    return;
  }
  windowServo.write(constrain(angle, 0, 180));
  Serial.printf(
      "Window servo: %d%%, angle=%d, pulse=%d us on GPIO %d\n",
      percent,
      angle,
      pulseWidthUs,
      WINDOW_SERVO_PIN);
}

void reconnectWiFi() {
  Serial.println("Wi-Fi disconnected; reconnecting...");
  WiFi.disconnect();
  WiFi.begin(ssid, password);
  lastWiFiAttemptMs = millis();
}