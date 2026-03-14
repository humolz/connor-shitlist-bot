# Connor's Shit List Prediction Bot — Setup Guide

## Step 1: Create a Discord Bot

1. Go to https://discord.com/developers/applications
2. Click **New Application** → name it something like "Shit List Bot"
3. Go to the **Bot** tab → click **Reset Token** → copy the token
4. Under **Privileged Gateway Intents**, enable:
   - **Server Members Intent**
   - **Message Content Intent**

## Step 2: Invite the Bot to Your Server

1. Go to the **OAuth2** tab → **URL Generator**
2. Check these scopes: `bot`, `applications.commands`
3. Under Bot Permissions, check:
   - Send Messages
   - Embed Links
   - Attach Files
   - Read Message History
   - Use Slash Commands
   - **Manage Roles** ← IMPORTANT for role stripping/restoring
4. Copy the generated URL and open it in your browser to invite the bot
5. **IMPORTANT**: Make sure the bot's role is placed **above** the roles you want it to manage in Server Settings → Roles

## Step 3: Install & Run

```bash
# Install dependencies
pip install -r requirements.txt

# Option A: Set your token as an environment variable
export DISCORD_BOT_TOKEN="your-token-here"
python bot.py

# Option B: Create config.json with your token, then run
python bot.py
```

## Step 4: First-Time Setup in Discord

Once the bot is online, Connor should run:
```
/shitlist_setup
```
This registers Connor as the admin who can start/close rounds.

## How It Works

### Connor starts a round:
```
/shitlist_start candidates: Dave, Mike, Sarah, Jake
```
This posts an announcement with **clickable buttons** for each candidate.

### Players place bets:
- Click a candidate button → pick from preset amounts (100, 500, 1000, 2500, 5000), Custom, or MAX
- Or use the command: `/predict name: Dave amount: 2500` (also supports `amount: max`)
- Or use `/bet` to open the betting panel anytime
- New players automatically get **10,000 Connor Coins** to start

### Connor closes the round:
```
/shitlist_close winner: Dave
```
- Winners split the pot (minimum 2x payout) and get stripped roles restored
- **Losers get ALL their roles stripped** until they win a future prediction

### Role Punishment:
- If you lose a prediction, all your assignable roles are removed
- You stay roleless until you win a prediction in a future round
- Connor can manually restore roles with `/shitlist_restore @user`

## All Commands

| Command | Who | What it does |
|---------|-----|--------------|
| `/shitlist_setup` | Connor | Register as admin (first time) |
| `/shitlist_start` | Connor | Start a prediction round |
| `/shitlist_close` | Connor | End round & pick the winner |
| `/shitlist_cancel` | Connor | Cancel round & refund all bets |
| `/shitlist_give` | Connor | Give coins to someone |
| `/shitlist_restore` | Connor | Manually restore someone's roles |
| `/shitlist_addadmin` | Connor | Add another admin |
| `/bet` | Anyone | Open betting panel with buttons |
| `/predict` | Anyone | Quick bet via command (supports `max`) |
| `/predictions` | Anyone | View current chart |
| `/balance` | Anyone | Check your coins + role status |
| `/leaderboard` | Anyone | Top coin holders |
| `/shitlist` | Anyone | View the official Shit List |
| `/history` | Anyone | Past round results |
| `/shitlist_help` | Anyone | Show help |
