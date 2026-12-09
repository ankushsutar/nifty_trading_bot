#!/bin/bash

# Colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${BLUE}>>> Authorization: STOPPING Nifty Trading Bot System... 🛑${NC}"

# Scope pkill strictly to current user so system/other-user PIDs are never touched
CURRENT_USER="$(id -un)"

# 1. Frontend
echo -e "Stopping Frontend..."
pkill -u "$CURRENT_USER" -f "npm run dev"
pkill -u "$CURRENT_USER" -f "next dev"
pkill -u "$CURRENT_USER" -f "next-server"
pkill -u "$CURRENT_USER" -f "node.*vite"

# 2. Send SIGINT first for graceful cleanup (allows strategies to close positions)
echo -e "Stopping Backend & Bot..."
# Match both module-style (-m bot.xxx) and file-style (xxx.py) launches
pkill -u "$CURRENT_USER" -INT -f "bot\.lifecycle_manager"
pkill -u "$CURRENT_USER" -INT -f "bot\.main"
pkill -u "$CURRENT_USER" -INT -f "uvicorn"
pkill -u "$CURRENT_USER" -INT -f "backend/server\.py"

echo -e "Waiting for processes to exit..."
sleep 4

# 3. Force Kill — anything still running gets SIGKILL
echo -e "${RED}Ensuring all processes are dead...${NC}"
pkill -u "$CURRENT_USER" -9 -f "bot\.lifecycle_manager"
pkill -u "$CURRENT_USER" -9 -f "bot\.main"
pkill -u "$CURRENT_USER" -9 -f "uvicorn"
pkill -u "$CURRENT_USER" -9 -f "backend/server\.py"
pkill -u "$CURRENT_USER" -9 -f "run\.sh"
pkill -u "$CURRENT_USER" -9 -f "lifecycle_manager\.py"   # legacy filename fallback
pkill -u "$CURRENT_USER" -9 -f "bot/main\.py"            # legacy filename fallback

# 4. Clean Ports
echo -e "Cleaning ports 8000 and 3000..."
fuser -k 8000/tcp 2>/dev/null
fuser -k 3000/tcp 2>/dev/null

# 5. Global Kill Switch Lock (Fallback for lifecycle manager)
touch .stop_signal
echo -e "🔒 Global Kill Switch Activated (.stop_signal created)"

echo -e "${GREEN}>>> System Shutdown Complete. ✅${NC}"
