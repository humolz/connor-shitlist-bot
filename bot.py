"""
Connor's Shit List Prediction Bot
==================================
A Discord bot where users bet on who's next on Connor's "Shit List".
- Connor starts a prediction round with candidates
- Users place bets via buttons (preset amounts, custom, or MAX)
- A live chart updates in real-time showing the current prediction spread
- Connor closes the round and picks the winner
- Winners earn "Connor Coins" 💰 — a flex-only currency
- LOSERS get ALL their roles stripped until they win a future round
"""

import discord
from discord import app_commands
from discord.ext import commands
from discord import ui
import json
import os
import io
import math
from datetime import datetime, timezone
from collections import defaultdict

# ── Matplotlib setup (headless) ──────────────────────────────────────────────
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

# ── Config ───────────────────────────────────────────────────────────────────
DATA_FILE = "data.json"
EMBED_COLOR = 0xFF4444          # Red theme
COIN_EMOJI = "💰"
COIN_NAME = "Connor Coins"
STARTING_BALANCE = 10000        # New players start with 10,000
BROKE_BAILOUT = 1000            # Broke players get this at next round start
PRESET_BETS = [100, 500, 1000, 2500, 5000]  # Quick-bet buttons

# ── Persistence ──────────────────────────────────────────────────────────────

def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r") as f:
            return json.load(f)
    return {
        "wallets": {},          # { "user_id": { "balance": int, "wins": int, "total_bets": int } }
        "round": None,          # active prediction round
        "history": [],          # past rounds
        "shitlist": [],         # the official shit list (ordered)
        "admin_ids": [],        # Connor's user ID(s) — fallback if no role set
        "admin_role_id": None,  # Discord role ID — anyone with this role is an admin
        "stripped_roles": {},   # { "user_id": [ role_id, role_id, ... ] } — roles taken from losers
    }


def save_data(data):
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2, default=str)


def get_wallet(data, user_id: str):
    """Get or create a wallet for a user."""
    if user_id not in data["wallets"]:
        data["wallets"][user_id] = {"balance": STARTING_BALANCE, "wins": 0, "total_bets": 0}
    return data["wallets"][user_id]


# ── Chart Generation ─────────────────────────────────────────────────────────

def generate_chart(round_data: dict) -> io.BytesIO:
    """Generate a bar chart showing current prediction spread."""
    candidates = round_data["candidates"]
    predictions = round_data["predictions"]

    # Tally votes and coins per candidate
    vote_counts = defaultdict(int)
    coin_totals = defaultdict(int)
    for pred in predictions.values():
        vote_counts[pred["pick"]] += 1
        coin_totals[pred["pick"]] += pred["amount"]

    names = list(candidates)
    votes = [vote_counts[n] for n in names]
    coins = [coin_totals[n] for n in names]
    total_votes = sum(votes) or 1

    # Colors — gradient from yellow to red based on vote share
    colors = []
    for v in votes:
        ratio = v / total_votes
        r = 1.0
        g = max(0.2, 1.0 - ratio * 1.5)
        b = 0.15
        colors.append((r, g, b, 0.9))

    fig, ax = plt.subplots(figsize=(10, max(4, len(names) * 0.8)))
    fig.patch.set_facecolor("#2b2d31")
    ax.set_facecolor("#2b2d31")

    y_pos = range(len(names))
    bars = ax.barh(y_pos, votes, color=colors, edgecolor="#ffffff22", linewidth=0.5, height=0.6)

    ax.set_yticks(y_pos)
    ax.set_yticklabels(names, fontsize=13, fontweight="bold", color="white")
    ax.invert_yaxis()

    for i, (bar, v, c) in enumerate(zip(bars, votes, coins)):
        pct = (v / total_votes) * 100
        label = f"  {v} vote{'s' if v != 1 else ''} ({pct:.0f}%)  •  {c:,} {COIN_NAME}"
        ax.text(bar.get_width() + 0.1, bar.get_y() + bar.get_height() / 2,
                label, va="center", fontsize=10, color="#dddddd")

    ax.set_xlabel("Predictions", fontsize=12, color="#aaaaaa", labelpad=10)
    ax.set_title(
        f"🔥  Who's Next on the Shit List?  🔥\n"
        f"{sum(votes)} total predictions  •  {sum(coins):,} {COIN_NAME} on the line",
        fontsize=14, fontweight="bold", color="white", pad=15
    )

    ax.xaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    ax.tick_params(axis="x", colors="#888888")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["bottom"].set_color("#555555")
    ax.spines["left"].set_color("#555555")

    plt.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


# ── Bot Setup ────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
data = load_data()


def is_admin(interaction: discord.Interaction) -> bool:
    """Check if user has the admin role or is in the admin ID list."""
    # Check admin role first
    admin_role_id = data.get("admin_role_id")
    if admin_role_id and interaction.guild:
        member = interaction.guild.get_member(interaction.user.id)
        if member:
            for role in member.roles:
                if str(role.id) == str(admin_role_id):
                    return True
    # Fallback to ID list
    return str(interaction.user.id) in data["admin_ids"]


# ══════════════════════════════════════════════════════════════════════════════
#  ROLE STRIPPING / RESTORING SYSTEM
# ══════════════════════════════════════════════════════════════════════════════

async def strip_roles(guild: discord.Guild, user_id: str):
    """Strip all removable roles from a loser and store them for later."""
    member = guild.get_member(int(user_id))
    if not member:
        return

    # Get all roles except @everyone and roles the bot can't manage
    removable_roles = [
        r for r in member.roles
        if r != guild.default_role
        and r.is_assignable()  # Bot must be able to manage this role
        and not r.managed       # Skip bot/integration roles
    ]

    if not removable_roles:
        return

    # Store the role IDs so we can give them back later
    role_ids = [r.id for r in removable_roles]

    # Merge with any previously stored roles (in case they lost multiple times)
    existing = data["stripped_roles"].get(user_id, [])
    merged = list(set(existing + role_ids))
    data["stripped_roles"][user_id] = merged

    # Actually remove the roles
    try:
        await member.remove_roles(*removable_roles, reason="Lost a Shit List prediction — roles stripped!")
    except discord.Forbidden:
        print(f"Cannot remove roles from {member.display_name} — missing permissions")
    except Exception as e:
        print(f"Error removing roles from {member.display_name}: {e}")


async def restore_roles(guild: discord.Guild, user_id: str):
    """Restore all stripped roles to a winner."""
    if user_id not in data["stripped_roles"]:
        return

    member = guild.get_member(int(user_id))
    if not member:
        return

    role_ids = data["stripped_roles"][user_id]
    roles_to_add = []
    for rid in role_ids:
        role = guild.get_role(rid)
        if role and role.is_assignable():
            roles_to_add.append(role)

    if roles_to_add:
        try:
            await member.add_roles(*roles_to_add, reason="Won a Shit List prediction — roles restored!")
        except discord.Forbidden:
            print(f"Cannot restore roles to {member.display_name} — missing permissions")
        except Exception as e:
            print(f"Error restoring roles to {member.display_name}: {e}")

    # Clear stored roles
    del data["stripped_roles"][user_id]


# ══════════════════════════════════════════════════════════════════════════════
#  BET SELECTION UI (Buttons + Modal)
# ══════════════════════════════════════════════════════════════════════════════

class CustomBetModal(ui.Modal, title="Custom Bet"):
    """Modal popup for entering a custom bet amount."""
    amount_input = ui.TextInput(
        label="How many Connor Coins?",
        placeholder="Enter a number (e.g. 3500)",
        required=True,
        max_length=10
    )

    def __init__(self, candidate: str):
        super().__init__()
        self.candidate = candidate

    async def on_submit(self, interaction: discord.Interaction):
        try:
            amount = int(self.amount_input.value.replace(",", "").strip())
        except ValueError:
            await interaction.response.send_message("❌ That's not a valid number!", ephemeral=True)
            return

        if amount <= 0:
            await interaction.response.send_message("❌ Amount must be positive!", ephemeral=True)
            return

        await place_bet(interaction, self.candidate, amount)


class BetAmountView(ui.View):
    """Row of buttons: preset amounts + Custom + MAX."""
    def __init__(self, candidate: str, user_balance: int):
        super().__init__(timeout=120)
        self.candidate = candidate

        # Add preset bet buttons
        for amount in PRESET_BETS:
            btn = ui.Button(
                label=f"{amount:,}",
                style=discord.ButtonStyle.primary,
                custom_id=f"bet_{amount}",
                disabled=(amount > user_balance)
            )
            btn.callback = self.make_preset_callback(amount)
            self.add_item(btn)

        # Custom button
        custom_btn = ui.Button(
            label="Custom",
            style=discord.ButtonStyle.secondary,
            emoji="✏️",
            custom_id="bet_custom"
        )
        custom_btn.callback = self.custom_callback
        self.add_item(custom_btn)

        # MAX button
        max_btn = ui.Button(
            label=f"MAX ({user_balance:,})",
            style=discord.ButtonStyle.danger,
            custom_id="bet_max",
            disabled=(user_balance <= 0)
        )
        max_btn.callback = self.make_preset_callback(user_balance)
        self.add_item(max_btn)

    def make_preset_callback(self, amount: int):
        async def callback(interaction: discord.Interaction):
            await place_bet(interaction, self.candidate, amount)
        return callback

    async def custom_callback(self, interaction: discord.Interaction):
        modal = CustomBetModal(self.candidate)
        await interaction.response.send_modal(modal)


class CandidateSelectView(ui.View):
    """Buttons for each candidate to pick from."""
    def __init__(self, candidates: list[str]):
        super().__init__(timeout=300)
        # Color cycle for candidate buttons
        styles = [
            discord.ButtonStyle.primary,
            discord.ButtonStyle.success,
            discord.ButtonStyle.secondary,
            discord.ButtonStyle.primary,
            discord.ButtonStyle.success,
        ]
        for i, name in enumerate(candidates):
            btn = ui.Button(
                label=name,
                style=styles[i % len(styles)],
                custom_id=f"candidate_{i}",
                emoji="🎯"
            )
            btn.callback = self.make_candidate_callback(name)
            self.add_item(btn)

    def make_candidate_callback(self, candidate: str):
        async def callback(interaction: discord.Interaction):
            uid = str(interaction.user.id)
            wallet = get_wallet(data, uid)

            # Calculate effective balance (refund old bet if switching)
            effective_balance = wallet["balance"]
            if data["round"] and uid in data["round"]["predictions"]:
                effective_balance += data["round"]["predictions"][uid]["amount"]

            embed = discord.Embed(
                title=f"🎯 Betting on: {candidate}",
                description=(
                    f"Your balance: **{effective_balance:,} {COIN_NAME}** {COIN_EMOJI}\n\n"
                    f"Choose your bet amount:"
                ),
                color=EMBED_COLOR
            )
            view = BetAmountView(candidate, effective_balance)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

        return callback


# ── Core Bet Placement Logic ─────────────────────────────────────────────────

async def place_bet(interaction: discord.Interaction, candidate: str, amount: int):
    """Place or update a bet for the user."""
    if data["round"] is None:
        await interaction.response.send_message("❌ No active prediction round!", ephemeral=True)
        return

    uid = str(interaction.user.id)
    round_data = data["round"]
    wallet = get_wallet(data, uid)

    # Validate candidate
    matched = None
    for c in round_data["candidates"]:
        if c.lower() == candidate.lower():
            matched = c
            break
    if not matched:
        await interaction.response.send_message(f"❌ **{candidate}** isn't a candidate!", ephemeral=True)
        return

    # Refund old bet if exists
    if uid in round_data["predictions"]:
        old_bet = round_data["predictions"][uid]
        wallet["balance"] += old_bet["amount"]

    # Check balance
    if amount > wallet["balance"]:
        await interaction.response.send_message(
            f"❌ You only have **{wallet['balance']:,} {COIN_NAME}**! Can't bet {amount:,}.",
            ephemeral=True
        )
        return

    # Place bet
    wallet["balance"] -= amount
    wallet["total_bets"] += 1
    round_data["predictions"][uid] = {
        "pick": matched,
        "amount": amount,
        "username": interaction.user.display_name,
        "placed_at": datetime.now(timezone.utc).isoformat()
    }
    save_data(data)

    total_on_pick = sum(1 for p in round_data["predictions"].values() if p["pick"] == matched)

    # Send or edit response depending on context
    msg_content = (
        f"✅ **{interaction.user.display_name}** bet **{amount:,} {COIN_NAME}** {COIN_EMOJI} on **{matched}**!\n"
        f"📊 {total_on_pick} prediction(s) on {matched} so far | Balance: {wallet['balance']:,} {COIN_NAME}"
    )

    try:
        # If this came from a button/modal, the response might already be sent
        if interaction.response.is_done():
            await interaction.followup.send(msg_content)
        else:
            await interaction.response.send_message(msg_content)
    except Exception:
        await interaction.followup.send(msg_content)

    # Update the live chart
    await update_live_chart(round_data)


async def update_live_chart(round_data: dict):
    """Update the pinned chart message with new data."""
    try:
        if round_data.get("message_id") and round_data.get("channel_id"):
            channel = bot.get_channel(int(round_data["channel_id"]))
            if channel:
                try:
                    msg = await channel.fetch_message(int(round_data["message_id"]))
                    chart_buf = generate_chart(round_data)
                    await msg.edit(
                        content=f"📊 **Live Prediction Chart** (updated <t:{int(datetime.now(timezone.utc).timestamp())}:R>)",
                        attachments=[discord.File(chart_buf, filename="predictions.png")]
                    )
                except discord.NotFound:
                    chart_buf = generate_chart(round_data)
                    new_msg = await channel.send(
                        content="📊 **Live Prediction Chart** (updates with each bet)",
                        file=discord.File(chart_buf, filename="predictions.png")
                    )
                    round_data["message_id"] = str(new_msg.id)
                    round_data["channel_id"] = str(channel.id)
                    save_data(data)
    except Exception as e:
        print(f"Chart update error: {e}")


# ══════════════════════════════════════════════════════════════════════════════
#  EVENTS
# ══════════════════════════════════════════════════════════════════════════════

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user} (ID: {bot.user.id})")
    try:
        synced = await bot.tree.sync()
        print(f"✅ Synced {len(synced)} slash commands")
    except Exception as e:
        print(f"❌ Failed to sync commands: {e}")


# ══════════════════════════════════════════════════════════════════════════════
#  ADMIN COMMANDS (Connor only)
# ══════════════════════════════════════════════════════════════════════════════

@bot.tree.command(name="sl_setup", description="🔧 Register yourself as the Shit List admin (first-time setup)")
async def sl_setup(interaction: discord.Interaction):
    uid = str(interaction.user.id)
    if data["admin_ids"] and uid not in data["admin_ids"]:
        await interaction.response.send_message(
            "❌ An admin is already registered. Ask them to add you with `/sl_admin`.",
            ephemeral=True
        )
        return
    if uid not in data["admin_ids"]:
        data["admin_ids"].append(uid)
        save_data(data)
    await interaction.response.send_message(
        f"✅ **{interaction.user.display_name}** is now a Shit List admin!\n"
        f"You can now use `/sl_start`, `/sl_close`, and other admin commands.",
        ephemeral=True
    )


@bot.tree.command(name="sl_setrole", description="🔧 Set a Discord role as the admin role (admin only)")
@app_commands.describe(role="The role that grants access to admin commands")
async def sl_setrole(interaction: discord.Interaction, role: discord.Role):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only admins can set the admin role.", ephemeral=True)
        return
    data["admin_role_id"] = str(role.id)
    save_data(data)
    await interaction.response.send_message(
        f"✅ **{role.name}** is now the Shit List admin role!\n"
        f"Anyone with this role can use admin commands."
    )


@bot.tree.command(name="sl_admin", description="🔧 Add another admin by user (admin only)")
@app_commands.describe(user="The user to make an admin")
async def sl_admin(interaction: discord.Interaction, user: discord.Member):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only admins can use this command.", ephemeral=True)
        return
    uid = str(user.id)
    if uid not in data["admin_ids"]:
        data["admin_ids"].append(uid)
        save_data(data)
    await interaction.response.send_message(f"✅ **{user.display_name}** is now a Shit List admin!")


@bot.tree.command(name="sl_start", description="🔥 Start a new prediction round (admin only)")
@app_commands.describe(
    candidates="Comma-separated list of names (e.g. 'Dave, Mike, Sarah, Jake')",
    description="Optional description for this round"
)
async def sl_start(interaction: discord.Interaction, candidates: str, description: str = None):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only Connor can start a prediction round.", ephemeral=True)
        return

    if data["round"] is not None:
        await interaction.response.send_message(
            "❌ There's already an active round! Use `/sl_close` to end it first.",
            ephemeral=True
        )
        return

    names = [n.strip() for n in candidates.split(",") if n.strip()]
    if len(names) < 2:
        await interaction.response.send_message("❌ You need at least 2 candidates!", ephemeral=True)
        return

    data["round"] = {
        "candidates": names,
        "predictions": {},
        "description": description or "Who's getting added to the Shit List next?",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "started_by": str(interaction.user.id),
        "message_id": None,
        "channel_id": None,
    }

    # ── Broke player bailout: give 1,000 coins to anyone at 0 ──
    bailed_out = []
    for uid, wallet in data["wallets"].items():
        if wallet["balance"] <= 0 and wallet["total_bets"] > 0:
            wallet["balance"] = BROKE_BAILOUT
            bailed_out.append(uid)

    save_data(data)

    # Build the announcement embed
    embed = discord.Embed(
        title="🔥 SHIT LIST PREDICTIONS ARE OPEN 🔥",
        description=data["round"]["description"],
        color=EMBED_COLOR,
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(
        name="📋 Candidates",
        value="\n".join(f"**{i+1}.** {name}" for i, name in enumerate(names)),
        inline=False
    )
    embed.add_field(
        name="How to Play",
        value=(
            f"Click a name below to place your bet!\n"
            f"New players start with **{STARTING_BALANCE:,} {COIN_NAME}** {COIN_EMOJI}\n"
            f"Choose preset amounts, type a custom bet, or go **MAX**!\n\n"
            f"⚠️ **LOSERS GET THEIR ROLES STRIPPED** until they win again!"
        ),
        inline=False
    )
    # Notify about bailed-out players
    if bailed_out:
        bailed_names = []
        for uid in bailed_out:
            try:
                member = interaction.guild.get_member(int(uid))
                bailed_names.append(member.display_name if member else f"User {uid}")
            except:
                bailed_names.append(f"User {uid}")
        embed.add_field(
            name=f"🪙 Bailout — {BROKE_BAILOUT:,} {COIN_NAME} Restart",
            value=(
                f"These broke players got a second chance:\n"
                + "\n".join(f"• **{name}**" for name in bailed_names)
            ),
            inline=False
        )

    embed.set_footer(text="Connor will close betting when the Shit List is updated")

    # Send embed + candidate selection buttons
    candidate_view = CandidateSelectView(names)
    await interaction.response.send_message(embed=embed, view=candidate_view)

    # Generate and send the initial chart
    chart_buf = generate_chart(data["round"])
    chart_msg = await interaction.channel.send(
        content="📊 **Live Prediction Chart** (updates with each bet)",
        file=discord.File(chart_buf, filename="predictions.png")
    )

    data["round"]["message_id"] = str(chart_msg.id)
    data["round"]["channel_id"] = str(interaction.channel.id)
    save_data(data)


@bot.tree.command(name="sl_close", description="🏁 Close predictions and pick the winner (admin only)")
@app_commands.describe(winner="The name of the person who made the Shit List")
async def sl_close(interaction: discord.Interaction, winner: str):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only Connor can close a prediction round.", ephemeral=True)
        return

    if data["round"] is None:
        await interaction.response.send_message("❌ No active prediction round.", ephemeral=True)
        return

    round_data = data["round"]
    winner = winner.strip()

    matched = None
    for c in round_data["candidates"]:
        if c.lower() == winner.lower():
            matched = c
            break

    if not matched:
        await interaction.response.send_message(
            f"❌ **{winner}** isn't a candidate! Options: {', '.join(round_data['candidates'])}",
            ephemeral=True
        )
        return

    # Defer because role operations can take time
    await interaction.response.defer()

    predictions = round_data["predictions"]
    total_pot = sum(p["amount"] for p in predictions.values())
    winner_preds = {uid: p for uid, p in predictions.items() if p["pick"].lower() == matched.lower()}
    loser_preds = {uid: p for uid, p in predictions.items() if p["pick"].lower() != matched.lower()}
    winner_pot = sum(p["amount"] for p in winner_preds.values()) or 1

    # ── Award winners & restore their roles ──
    results_text = []
    restored_text = []
    player_log = []  # Detailed log for every participant

    if winner_preds:
        for uid, pred in winner_preds.items():
            wallet = get_wallet(data, uid)
            share = math.floor((pred["amount"] / winner_pot) * total_pot)
            payout = max(share, pred["amount"] * 2)
            wallet["balance"] += payout
            wallet["wins"] += 1
            username = pred.get("username", f"User {uid}")
            results_text.append(f"🏆 **{username}** — bet {pred['amount']:,}, won **{payout:,}** {COIN_EMOJI}")

            net = payout - pred["amount"]  # net gain (payout includes their bet back effectively)
            player_log.append({
                "user_id": uid,
                "username": username,
                "pick": pred["pick"],
                "bet": pred["amount"],
                "result": "WIN",
                "payout": payout,
                "net": net,
                "balance_after": wallet["balance"],
            })

            # Restore roles if they had them stripped from a previous loss
            if uid in data["stripped_roles"]:
                await restore_roles(interaction.guild, uid)
                restored_text.append(f"🔓 **{username}** got their roles back!")
    else:
        results_text.append("Nobody predicted correctly! All bets are lost. 💀")

    # ── Strip roles from losers ──
    stripped_text = []
    for uid, pred in loser_preds.items():
        username = pred.get("username", f"User {uid}")
        await strip_roles(interaction.guild, uid)
        stripped_text.append(f"💀 **{username}** — ROLES STRIPPED")

        wallet = get_wallet(data, uid)
        player_log.append({
            "user_id": uid,
            "username": username,
            "pick": pred["pick"],
            "bet": pred["amount"],
            "result": "LOSS",
            "payout": 0,
            "net": -pred["amount"],
            "balance_after": wallet["balance"],
        })

    # Sort log: winners first, then by bet size descending
    player_log.sort(key=lambda x: (0 if x["result"] == "WIN" else 1, -x["bet"]))

    # Add to shit list
    if matched not in data["shitlist"]:
        data["shitlist"].append(matched)

    # Archive with full player log
    round_data["winner"] = matched
    round_data["closed_at"] = datetime.now(timezone.utc).isoformat()
    round_data["total_pot"] = total_pot
    round_data["player_log"] = player_log
    data["history"].append(round_data)
    data["round"] = None
    save_data(data)

    # Build results embed
    embed = discord.Embed(
        title="🏁 PREDICTIONS CLOSED — RESULTS ARE IN 🏁",
        description=f"**{matched}** has been added to the Shit List!",
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(
        name=f"💰 Total Pot: {total_pot:,} {COIN_NAME}",
        value="\n".join(results_text),
        inline=False
    )

    if stripped_text:
        embed.add_field(
            name="⚠️ Role Punishment — Losers",
            value="\n".join(stripped_text) + "\n\n*Win a future round to get your roles back!*",
            inline=False
        )

    if restored_text:
        embed.add_field(
            name="🔓 Roles Restored — Winners",
            value="\n".join(restored_text),
            inline=False
        )

    embed.add_field(
        name="📜 Current Shit List",
        value="\n".join(f"**{i+1}.** {name}" for i, name in enumerate(data["shitlist"])) or "Empty",
        inline=False
    )
    embed.set_footer(text=f"Use /lb to see the {COIN_NAME} rankings!")

    await interaction.followup.send(embed=embed)


@bot.tree.command(name="sl_cancel", description="❌ Cancel the current round & refund bets (admin only)")
async def sl_cancel(interaction: discord.Interaction):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only Connor can cancel a round.", ephemeral=True)
        return

    if data["round"] is None:
        await interaction.response.send_message("❌ No active prediction round.", ephemeral=True)
        return

    for uid, pred in data["round"]["predictions"].items():
        wallet = get_wallet(data, uid)
        wallet["balance"] += pred["amount"]

    data["round"] = None
    save_data(data)
    await interaction.response.send_message("✅ Round cancelled. All bets have been refunded.")


@bot.tree.command(name="sl_give", description="🎁 Give Connor Coins to a user (admin only)")
@app_commands.describe(user="Who to give coins to", amount="How many coins")
async def sl_give(interaction: discord.Interaction, user: discord.Member, amount: int):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only admins can give coins.", ephemeral=True)
        return
    if amount <= 0:
        await interaction.response.send_message("❌ Amount must be positive.", ephemeral=True)
        return

    wallet = get_wallet(data, str(user.id))
    wallet["balance"] += amount
    save_data(data)
    await interaction.response.send_message(f"✅ Gave **{amount:,} {COIN_NAME}** {COIN_EMOJI} to **{user.display_name}**!")


@bot.tree.command(name="sl_restore", description="🔓 Manually restore a user's roles (admin only)")
@app_commands.describe(user="The user to restore roles for")
async def sl_restore(interaction: discord.Interaction, user: discord.Member):
    if not is_admin(interaction):
        await interaction.response.send_message("❌ Only admins can use this.", ephemeral=True)
        return

    uid = str(user.id)
    if uid not in data["stripped_roles"]:
        await interaction.response.send_message(f"**{user.display_name}** doesn't have any stripped roles.", ephemeral=True)
        return

    await restore_roles(interaction.guild, uid)
    save_data(data)
    await interaction.response.send_message(f"✅ Restored all roles for **{user.display_name}**!")


# ══════════════════════════════════════════════════════════════════════════════
#  PLAYER COMMANDS
# ══════════════════════════════════════════════════════════════════════════════

@bot.tree.command(name="predict", description="🎯 Place your prediction bet on who's next on the Shit List")
@app_commands.describe(
    name="Who do you think is next? (must match a candidate)",
    amount="Connor Coins to bet — or type 'max' for all-in (default: 100)"
)
async def predict(interaction: discord.Interaction, name: str, amount: str = "100"):
    if data["round"] is None:
        await interaction.response.send_message(
            "❌ No active prediction round right now. Wait for Connor to start one!",
            ephemeral=True
        )
        return

    uid = str(interaction.user.id)
    wallet = get_wallet(data, uid)

    # Calculate effective balance
    effective_balance = wallet["balance"]
    if uid in data["round"]["predictions"]:
        effective_balance += data["round"]["predictions"][uid]["amount"]

    # Parse amount — support "max" keyword
    amount_str = amount.strip().lower().replace(",", "")
    if amount_str in ("max", "all", "allin", "all-in"):
        bet_amount = effective_balance
    else:
        try:
            bet_amount = int(amount_str)
        except ValueError:
            await interaction.response.send_message("❌ Invalid amount! Use a number or 'max'.", ephemeral=True)
            return

    await place_bet(interaction, name, bet_amount)


@bot.tree.command(name="bet", description="🎯 Open the betting panel with buttons to pick and bet")
async def bet_panel(interaction: discord.Interaction):
    if data["round"] is None:
        await interaction.response.send_message(
            "❌ No active prediction round right now. Wait for Connor to start one!",
            ephemeral=True
        )
        return

    uid = str(interaction.user.id)
    wallet = get_wallet(data, uid)

    # Show current bet if they have one
    current_bet_text = ""
    if uid in data["round"]["predictions"]:
        pred = data["round"]["predictions"][uid]
        current_bet_text = f"\n\nYour current bet: **{pred['amount']:,}** on **{pred['pick']}** *(will be refunded if you change)*"

    embed = discord.Embed(
        title="🎯 Place Your Prediction",
        description=(
            f"**Who's next on the Shit List?**\n\n"
            f"Your balance: **{wallet['balance']:,} {COIN_NAME}** {COIN_EMOJI}\n"
            f"Pick a candidate below to choose your bet amount!"
            f"{current_bet_text}"
        ),
        color=EMBED_COLOR
    )
    embed.set_footer(text="⚠️ Losers get their roles stripped!")

    view = CandidateSelectView(data["round"]["candidates"])
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


@bot.tree.command(name="chart", description="📊 Show the current prediction chart")
async def chart_cmd(interaction: discord.Interaction):
    if data["round"] is None:
        await interaction.response.send_message("❌ No active prediction round right now.", ephemeral=True)
        return

    chart_buf = generate_chart(data["round"])

    total_bets = len(data["round"]["predictions"])
    total_pot = sum(p["amount"] for p in data["round"]["predictions"].values())

    embed = discord.Embed(
        title="📊 Current Predictions",
        description=data["round"]["description"],
        color=EMBED_COLOR
    )
    embed.add_field(name="Total Bets", value=str(total_bets), inline=True)
    embed.add_field(name="Total Pot", value=f"{total_pot:,} {COIN_NAME}", inline=True)
    embed.set_image(url="attachment://predictions.png")

    await interaction.response.send_message(
        embed=embed,
        file=discord.File(chart_buf, filename="predictions.png")
    )


@bot.tree.command(name="bal", description="💰 Check your Connor Coin balance")
async def bal_cmd(interaction: discord.Interaction):
    uid = str(interaction.user.id)
    wallet = get_wallet(data, uid)

    embed = discord.Embed(
        title=f"{COIN_EMOJI} {interaction.user.display_name}'s Wallet",
        color=EMBED_COLOR
    )
    embed.add_field(name="Balance", value=f"**{wallet['balance']:,}** {COIN_NAME}", inline=True)
    embed.add_field(name="Wins", value=f"**{wallet['wins']}** 🏆", inline=True)
    embed.add_field(name="Total Bets", value=f"**{wallet['total_bets']}** 🎯", inline=True)

    # Role status
    if uid in data["stripped_roles"]:
        embed.add_field(
            name="⚠️ Role Status",
            value="**STRIPPED** — Win a prediction to get them back!",
            inline=False
        )

    # Current bet
    if data["round"] and uid in data["round"]["predictions"]:
        pred = data["round"]["predictions"][uid]
        embed.add_field(
            name="Current Bet",
            value=f"**{pred['amount']:,}** on **{pred['pick']}**",
            inline=False
        )

    save_data(data)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="lb", description="🏆 Show the Connor Coin leaderboard")
async def lb_cmd(interaction: discord.Interaction):
    wallets = data["wallets"]
    if not wallets:
        await interaction.response.send_message(f"No one has any {COIN_NAME} yet! Start betting!", ephemeral=True)
        return

    sorted_users = sorted(wallets.items(), key=lambda x: x[1]["balance"], reverse=True)[:15]
    sorted_users = [(uid, w) for uid, w in sorted_users if w["balance"] > 0]

    if not sorted_users:
        await interaction.response.send_message(f"No one has any {COIN_NAME} yet!", ephemeral=True)
        return

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, (uid, wallet) in enumerate(sorted_users):
        try:
            member = interaction.guild.get_member(int(uid))
            name = member.display_name if member else f"Unknown ({uid})"
        except:
            name = f"Unknown ({uid})"

        # Mark stripped users
        stripped = " ⚠️" if uid in data.get("stripped_roles", {}) else ""
        prefix = medals[i] if i < 3 else f"**{i+1}.**"
        lines.append(f"{prefix} **{name}** — {wallet['balance']:,} {COIN_EMOJI}  ({wallet['wins']} wins){stripped}")

    embed = discord.Embed(
        title=f"{COIN_EMOJI} Connor Coin Leaderboard {COIN_EMOJI}",
        description="\n".join(lines),
        color=0xFFD700
    )
    embed.set_footer(text=f"{COIN_NAME} are for flexing only — no real value! ⚠️ = roles stripped")

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="sl", description="📜 View the official Shit List")
async def sl_cmd(interaction: discord.Interaction):
    if not data["shitlist"]:
        await interaction.response.send_message("📜 The Shit List is empty... for now. 👀")
        return

    embed = discord.Embed(
        title="📜 Connor's Official Shit List 📜",
        description="\n".join(f"**{i+1}.** {name}" for i, name in enumerate(data["shitlist"])),
        color=EMBED_COLOR,
        timestamp=datetime.now(timezone.utc)
    )
    embed.set_footer(text="Who's next? Place your bets!")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="history", description="📚 View past prediction rounds (use /log for full details)")
async def history_cmd(interaction: discord.Interaction):
    if not data["history"]:
        await interaction.response.send_message("📚 No completed rounds yet.", ephemeral=True)
        return

    recent = data["history"][-10:]
    embed = discord.Embed(
        title="📚 Prediction History",
        description=f"Showing last {len(recent)} of {len(data['history'])} rounds\nUse `/log <number>` for full player breakdown",
        color=EMBED_COLOR
    )

    for i, rnd in enumerate(reversed(recent)):
        round_num = len(data["history"]) - i
        round_winner = rnd.get("winner", "Unknown")
        total_pot = rnd.get("total_pot", 0)
        num_bets = len(rnd.get("predictions", {}))
        log = rnd.get("player_log", [])
        winners_list = [p["username"] for p in log if p["result"] == "WIN"] if log else [
            p.get("username", "?") for p in rnd.get("predictions", {}).values()
            if p.get("pick", "").lower() == round_winner.lower()
        ]
        losers_count = len([p for p in log if p["result"] == "LOSS"]) if log else (num_bets - len(winners_list))

        embed.add_field(
            name=f"Round {round_num}: {round_winner} ✅",
            value=(
                f"Pot: {total_pot:,} {COIN_NAME} | {num_bets} bets\n"
                f"🏆 Winners: {', '.join(winners_list) if winners_list else 'Nobody!'}\n"
                f"💀 Losers: {losers_count}"
            ),
            inline=False
        )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="log", description="📋 View the full archived log of a specific round")
@app_commands.describe(round_number="Round number to view (see /history for the list)")
async def log_cmd(interaction: discord.Interaction, round_number: int):
    if not data["history"]:
        await interaction.response.send_message("📚 No completed rounds yet.", ephemeral=True)
        return

    if round_number < 1 or round_number > len(data["history"]):
        await interaction.response.send_message(
            f"❌ Invalid round number! Valid range: 1–{len(data['history'])}",
            ephemeral=True
        )
        return

    rnd = data["history"][round_number - 1]
    round_winner = rnd.get("winner", "Unknown")
    total_pot = rnd.get("total_pot", 0)
    candidates = rnd.get("candidates", [])
    log = rnd.get("player_log", [])
    predictions = rnd.get("predictions", {})
    started = rnd.get("started_at", "")
    closed = rnd.get("closed_at", "")

    # ── Main embed ──
    embed = discord.Embed(
        title=f"📋 Round {round_number} — Full Log",
        description=f"**Answer:** {round_winner}\n**Candidates:** {', '.join(candidates)}",
        color=EMBED_COLOR,
    )

    # Timestamps
    time_text = ""
    if started:
        try:
            ts = int(datetime.fromisoformat(started).timestamp())
            time_text += f"Started: <t:{ts}:F>\n"
        except:
            time_text += f"Started: {started}\n"
    if closed:
        try:
            ts = int(datetime.fromisoformat(closed).timestamp())
            time_text += f"Closed: <t:{ts}:F>"
        except:
            time_text += f"Closed: {closed}"
    if time_text:
        embed.add_field(name="🕐 Timeline", value=time_text, inline=False)

    embed.add_field(
        name="💰 Pot",
        value=f"**{total_pot:,}** {COIN_NAME} from {len(predictions)} players",
        inline=False
    )

    # ── Player-by-player breakdown ──
    if log:
        # Winners section
        winner_lines = []
        for p in log:
            if p["result"] == "WIN":
                net_str = f"+{p['net']:,}" if p["net"] >= 0 else f"{p['net']:,}"
                winner_lines.append(
                    f"🏆 **{p['username']}** — Picked **{p['pick']}** | "
                    f"Bet: {p['bet']:,} | Payout: **{p['payout']:,}** | "
                    f"Net: **{net_str}** | Balance after: {p['balance_after']:,}"
                )

        loser_lines = []
        for p in log:
            if p["result"] == "LOSS":
                loser_lines.append(
                    f"💀 **{p['username']}** — Picked **{p['pick']}** | "
                    f"Bet: {p['bet']:,} | Lost: **{p['bet']:,}** | "
                    f"Balance after: {p['balance_after']:,}"
                )

        if winner_lines:
            # Discord embed field limit is 1024 chars, so chunk if needed
            winner_text = "\n".join(winner_lines)
            if len(winner_text) <= 1024:
                embed.add_field(name="🏆 Winners", value=winner_text, inline=False)
            else:
                for chunk_i in range(0, len(winner_lines), 5):
                    chunk = "\n".join(winner_lines[chunk_i:chunk_i + 5])
                    label = "🏆 Winners" if chunk_i == 0 else "🏆 Winners (cont.)"
                    embed.add_field(name=label, value=chunk, inline=False)

        if loser_lines:
            loser_text = "\n".join(loser_lines)
            if len(loser_text) <= 1024:
                embed.add_field(name="💀 Losers", value=loser_text, inline=False)
            else:
                for chunk_i in range(0, len(loser_lines), 5):
                    chunk = "\n".join(loser_lines[chunk_i:chunk_i + 5])
                    label = "💀 Losers" if chunk_i == 0 else "💀 Losers (cont.)"
                    embed.add_field(name=label, value=chunk, inline=False)

        if not winner_lines:
            embed.add_field(name="🏆 Winners", value="Nobody predicted correctly!", inline=False)

    else:
        # Fallback for old rounds without player_log
        fallback_lines = []
        for uid, pred in predictions.items():
            username = pred.get("username", f"User {uid}")
            won = pred.get("pick", "").lower() == round_winner.lower()
            icon = "🏆" if won else "💀"
            result = "WIN" if won else "LOSS"
            fallback_lines.append(
                f"{icon} **{username}** — Picked **{pred.get('pick', '?')}** | "
                f"Bet: {pred.get('amount', 0):,} | {result}"
            )
        if fallback_lines:
            text = "\n".join(fallback_lines)
            if len(text) <= 1024:
                embed.add_field(name="📋 Players", value=text, inline=False)
            else:
                for chunk_i in range(0, len(fallback_lines), 5):
                    chunk = "\n".join(fallback_lines[chunk_i:chunk_i + 5])
                    label = "📋 Players" if chunk_i == 0 else "📋 Players (cont.)"
                    embed.add_field(name=label, value=chunk, inline=False)

    # Summary stats
    if log:
        total_won = sum(p["payout"] for p in log if p["result"] == "WIN")
        total_lost = sum(p["bet"] for p in log if p["result"] == "LOSS")
        biggest_win = max((p for p in log if p["result"] == "WIN"), key=lambda x: x["payout"], default=None)
        biggest_loss = max((p for p in log if p["result"] == "LOSS"), key=lambda x: x["bet"], default=None)

        stats_lines = [f"Total paid out: **{total_won:,}** {COIN_NAME}", f"Total lost by losers: **{total_lost:,}** {COIN_NAME}"]
        if biggest_win:
            stats_lines.append(f"Biggest win: **{biggest_win['username']}** (+{biggest_win['payout']:,})")
        if biggest_loss:
            stats_lines.append(f"Biggest loss: **{biggest_loss['username']}** (-{biggest_loss['bet']:,})")
        embed.add_field(name="📊 Round Stats", value="\n".join(stats_lines), inline=False)

    embed.set_footer(text=f"Round {round_number} of {len(data['history'])} | Use /history to see all rounds")

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="stats", description="📊 View a player's full prediction history across all rounds")
@app_commands.describe(user="The user to look up (leave blank for yourself)")
async def stats_cmd(interaction: discord.Interaction, user: discord.Member = None):
    target = user or interaction.user
    uid = str(target.id)

    wallet = get_wallet(data, uid)

    # Gather all rounds this player participated in
    rounds_played = []
    for i, rnd in enumerate(data["history"]):
        round_num = i + 1
        log = rnd.get("player_log", [])
        preds = rnd.get("predictions", {})

        # Check player_log first, then fall back to predictions
        player_entry = None
        for p in log:
            if p["user_id"] == uid:
                player_entry = p
                break

        if player_entry is None and uid in preds:
            pred = preds[uid]
            won = pred.get("pick", "").lower() == rnd.get("winner", "").lower()
            player_entry = {
                "pick": pred.get("pick", "?"),
                "bet": pred.get("amount", 0),
                "result": "WIN" if won else "LOSS",
                "payout": 0,
                "net": -pred.get("amount", 0) if not won else 0,
            }

        if player_entry:
            rounds_played.append((round_num, rnd.get("winner", "?"), player_entry))

    if not rounds_played:
        await interaction.response.send_message(
            f"**{target.display_name}** hasn't participated in any rounds yet.",
            ephemeral=True
        )
        return

    # Stats
    total_rounds = len(rounds_played)
    wins = sum(1 for _, _, p in rounds_played if p["result"] == "WIN")
    losses = total_rounds - wins
    total_wagered = sum(p["bet"] for _, _, p in rounds_played)
    total_net = sum(p["net"] for _, _, p in rounds_played)
    win_rate = (wins / total_rounds * 100) if total_rounds > 0 else 0

    embed = discord.Embed(
        title=f"📊 {target.display_name}'s Prediction Stats",
        color=EMBED_COLOR
    )
    embed.add_field(name="Balance", value=f"**{wallet['balance']:,}** {COIN_NAME}", inline=True)
    embed.add_field(name="Win Rate", value=f"**{win_rate:.0f}%** ({wins}W / {losses}L)", inline=True)
    embed.add_field(name="Rounds Played", value=f"**{total_rounds}**", inline=True)
    embed.add_field(name="Total Wagered", value=f"**{total_wagered:,}** {COIN_NAME}", inline=True)

    net_str = f"+{total_net:,}" if total_net >= 0 else f"{total_net:,}"
    net_emoji = "📈" if total_net >= 0 else "📉"
    embed.add_field(name="Net Profit/Loss", value=f"{net_emoji} **{net_str}** {COIN_NAME}", inline=True)

    # Role status
    if uid in data.get("stripped_roles", {}):
        embed.add_field(name="⚠️ Roles", value="**STRIPPED**", inline=True)

    # Recent round history (last 10)
    recent = rounds_played[-10:]
    history_lines = []
    for round_num, answer, p in reversed(recent):
        icon = "🏆" if p["result"] == "WIN" else "💀"
        net = p.get("net", 0)
        net_s = f"+{net:,}" if net >= 0 else f"{net:,}"
        history_lines.append(
            f"{icon} **R{round_num}** — Picked **{p['pick']}** "
            f"(answer: {answer}) | Bet: {p['bet']:,} | {net_s}"
        )

    history_text = "\n".join(history_lines)
    if len(history_text) <= 1024:
        embed.add_field(name=f"📋 Recent Rounds (last {len(recent)})", value=history_text, inline=False)
    else:
        for chunk_i in range(0, len(history_lines), 5):
            chunk = "\n".join(history_lines[chunk_i:chunk_i + 5])
            label = f"📋 Recent Rounds" if chunk_i == 0 else "📋 (cont.)"
            embed.add_field(name=label, value=chunk, inline=False)

    embed.set_footer(text=f"Total rounds in history: {len(data['history'])}")

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="sl_help", description="❓ How to use the Shit List Prediction Bot")
async def sl_help(interaction: discord.Interaction):
    embed = discord.Embed(
        title=f"{COIN_EMOJI} Shit List Prediction Bot — Help {COIN_EMOJI}",
        description=f"Bet on who's next on Connor's Shit List and earn {COIN_NAME}!",
        color=EMBED_COLOR
    )
    embed.add_field(
        name="🎮 Player Commands",
        value=(
            "**/bet** — Open the betting panel with buttons\n"
            "**/predict** `<name>` `<amount|max>` — Quick bet via command\n"
            "**/chart** — View the live prediction chart\n"
            "**/bal** — Check your Connor Coins\n"
            "**/lb** — Leaderboard (top coin holders)\n"
            "**/sl** — View the official Shit List\n"
            "**/history** — Past rounds summary\n"
            "**/log** `<number>` — Full archived log of a round\n"
            "**/stats** `[user]` — Your (or someone's) full stats"
        ),
        inline=False
    )
    embed.add_field(
        name="👑 Admin Commands (Connor)",
        value=(
            "**/sl_setup** — Register as admin (first time)\n"
            "**/sl_setrole** `<role>` — Set admin role (recommended!)\n"
            "**/sl_start** `<candidates>` — Start a prediction round\n"
            "**/sl_close** `<winner>` — End round & pick winner\n"
            "**/sl_cancel** — Cancel round & refund bets\n"
            "**/sl_give** `<user>` `<amount>` — Give coins\n"
            "**/sl_restore** `<user>` — Restore someone's roles\n"
            "**/sl_admin** `<user>` — Add admin by user"
        ),
        inline=False
    )
    embed.add_field(
        name=f"💰 How {COIN_NAME} Work",
        value=(
            f"• New players start with **{STARTING_BALANCE:,} {COIN_NAME}**\n"
            f"• Bet with preset buttons ({', '.join(f'{b:,}' for b in PRESET_BETS)}), custom, or MAX\n"
            f"• Winners split the total pot proportionally (min 2x payout)\n"
            f"• **LOSERS get ALL ROLES STRIPPED** until they win again!\n"
            f"• Coins are for **flexing only** — no real value!"
        ),
        inline=False
    )
    await interaction.response.send_message(embed=embed)


# ── Autocomplete ─────────────────────────────────────────────────────────────

@predict.autocomplete("name")
async def predict_name_autocomplete(interaction: discord.Interaction, current: str):
    if data["round"] is None:
        return []
    return [
        app_commands.Choice(name=c, value=c)
        for c in data["round"]["candidates"]
        if current.lower() in c.lower()
    ][:25]


@sl_close.autocomplete("winner")
async def close_winner_autocomplete(interaction: discord.Interaction, current: str):
    if data["round"] is None:
        return []
    return [
        app_commands.Choice(name=c, value=c)
        for c in data["round"]["candidates"]
        if current.lower() in c.lower()
    ][:25]


# ── Run ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    TOKEN = os.getenv("DISCORD_BOT_TOKEN")
    if not TOKEN:
        if os.path.exists("config.json"):
            with open("config.json") as f:
                cfg = json.load(f)
                TOKEN = cfg.get("token")

    if not TOKEN:
        print("❌ No bot token found!")
        print("   Set DISCORD_BOT_TOKEN environment variable")
        print('   OR create a config.json with: {"token": "YOUR_TOKEN_HERE"}')
        sys.exit(1)

    bot.run(TOKEN)
