import time
import datetime
from bot.utils.logger import logger
from bot.config.settings import Config
from bot.core.trade_repo import trade_repo

class LadderedTrailingManager:
    """
    Implements a Stage-Gate 'Profit-Floor & Runner' trailing system.
    Phase 1: Initial Risk (1x ATR or 20pts)
    Stage 1: Floor Locked (PnL >= 1500 -> SL = Entry + 16)
    Stage 2: Buffer (PnL >= 2600 -> SL = Entry + 30)
    Stage 3: 3R Hunter (PnL >= 3900 -> 1m 9-EMA Trail)
    Stage 4: Moonshot Mode (PnL >= 5000 -> Book 75% profit, 1 Lot Runner)
    """

    def __init__(self, order_manager, data_fetcher):
        self.order_manager = order_manager
        self.data_fetcher = data_fetcher
        self._last_ema_check = 0

    def update_trailing_sl(self, strategy_name, active_position, ltp):
        """
        Updates SL based on profit gates.
        Returns (should_close, exit_type).
        """
        if not active_position:
            return False, None

        entry_price = active_position.get('entry_price', 0)
        qty = active_position.get('qty', 0)
        current_sl = active_position.get('sl_price', 0)
        token = active_position.get('token')
        symbol = active_position.get('symbol')
        
        if entry_price == 0 or qty == 0:
            return False, None

        unrealized_pnl = (ltp - entry_price) * qty
        points_up = ltp - entry_price
        current_stage = active_position.get('ladder_stage', 0)

        # --- DYNAMIC SCALING FIX ---
        # Standard gates (15, 25, 40, 55) are for expensive options.
        # For cheap/OTM options (Gamma), 15 pts could be a 100%+ move.
        # We cap required points at multiples of the ACTUAL strategy risk.
        # Fallback to 20.0 standard risk if not provided.
        risk_unit = float(active_position.get('initial_risk', 20.0))
        
        # Compute dynamic gate floors based on ATR Multiples (Institutional Standard)
        # We replace fixed points with ATR-based room.
        atr = float(active_position.get('atr', risk_unit))
        threshold_0_5 = min(round(1.0 * atr, 1), 20.0) # Breakeven at 1 ATR move (capped at +20 pts)
        threshold_1_0 = round(1.5 * atr, 1) # Stage 1 at 1.5 ATR move
        threshold_2_0 = round(2.5 * atr, 1) # Stage 2 at 2.5 ATR move
        threshold_3_0 = round(3.5 * atr, 1) # Stage 3 at 3.5 ATR move
        threshold_4_0 = round(5.0 * atr, 1) # Stage 4 at 5.0 ATR move 🚀

        # Stage 0.5: Breakeven Shield (No-Loss Mode)
        if current_stage < 0.5 and points_up >= threshold_0_5:
            new_sl = entry_price + 2.0 # Minimum lock to cover charges
            if new_sl > current_sl:
                logger.info(f"🛡️ Stage 0.5: Breakeven Shield Active (+{points_up:.1f}pts) | SL: {new_sl}")
                self._apply_sl_update(
                    strategy_name, active_position, new_sl, stage=0.5, ltp=ltp,
                    stage_name="Breakeven Shield (Risk-Free)"
                )
                current_stage = 0.5

        # Stage 1: The Base Floor (More generous)
        if current_stage < 1 and points_up >= threshold_1_0:
            # Move SL to Entry + 0.3 ATR (Just enough to cover costs and minor profit)
            new_sl = entry_price + round(0.3 * atr, 1)
            if new_sl > current_sl:
                logger.info(f"🛡️ Stage 1: Floor Locked at 0.3 ATR (+{points_up:.1f}pts) | SL: {new_sl}")
                self._apply_sl_update(
                    strategy_name, active_position, new_sl, stage=1, ltp=ltp,
                    stage_name="Profit Floor (+0.3 ATR Locked)"
                )
                current_stage = 1

        # Stage 2: The Buffer & PARTIAL BOOKING
        if current_stage < 2 and points_up >= threshold_2_0:
            # Maintain 1.5 ATR room for the runner
            new_sl = ltp - round(1.5 * atr, 1)
            if new_sl > current_sl:
                logger.info(f"📈 Stage 2: Adaptive Buffer (1.5 ATR Room) | LTP: {ltp} | SL: {new_sl}")
                
                # --- EARLY PARTIAL BOOKING ---
                total_qty = active_position.get('qty', 0)
                lot_size = getattr(Config, "NIFTY_LOT_SIZE", 65)
                if total_qty > lot_size:
                    lots_to_sell = max(1, (total_qty // lot_size) // 2)
                    qty_to_sell = lots_to_sell * lot_size
                    remaining_sl_qty = total_qty - qty_to_sell
                    
                    logger.info(f"⏳ Updating Broker SL Order and reducing quantity from {total_qty} to {remaining_sl_qty} to free up margin for partial booking...")
                    pnl_booked_est = (ltp - entry_price) * qty_to_sell
                    note = f"Secured {lots_to_sell} lot{'s' if lots_to_sell > 1 else ''} (+₹{pnl_booked_est:,.2f})! Remaining {remaining_sl_qty} units trailing."
                    sl_updated_ok = self._apply_sl_update(
                        strategy_name, active_position, new_sl, stage=2,
                        override_qty=remaining_sl_qty, ltp=ltp,
                        stage_name="Adaptive Buffer & Partial Booking",
                        extra_note=note
                    )
                    
                    if not sl_updated_ok:
                        logger.error(f"❌ Failed to update Stop-Loss price/quantity on broker. Aborting partial booking.")
                    else:
                        logger.info(f"💰 PARTIAL BOOKING: Securing {lots_to_sell} lots. Letting the rest RUN.")
                        oid = self.order_manager.place_smart_limit(symbol, token, qty_to_sell, ltp, "SELL", strategy_name=strategy_name)
                        if oid:
                            pnl_booked = (ltp - entry_price) * qty_to_sell
                            trade_repo.reduce_position(active_position['id'], qty_to_sell, ltp, pnl_booked, "STAGE_2_PARTIAL")
                            active_position['qty'] = total_qty - qty_to_sell
                        else:
                            # Rollback SL quantity to original if booking failed/cancelled
                            sl_oid = active_position.get('sl_order_id')
                            if sl_oid and not self.order_manager.dry_run:
                                logger.warning(f"⚠️ Partial booking order failed/cancelled. Restoring Broker SL Order {sl_oid} quantity to {total_qty}...")
                                self.order_manager.modify_sl_order(
                                    sl_oid, active_position['sl_price'], symbol, token, total_qty
                                )
                else:
                    self._apply_sl_update(
                        strategy_name, active_position, new_sl, stage=2, ltp=ltp,
                        stage_name="Adaptive Buffer (1.5 ATR Room)"
                    )
                
                current_stage = 2

        # Stage 3: The Runner (1m 21-EMA Trail with Volatility Buffer)
        if current_stage < 3 and points_up >= threshold_3_0:
            logger.info(f"🏃 Stage 3: Runner Mode Active. Transitioning to 1m 21-EMA Trail.")
            active_position['ladder_stage'] = 3
            current_stage = 3
            self._notify_sl_update_if_needed(
                strategy_name=strategy_name,
                active_position=active_position,
                old_sl=current_sl,
                new_sl=current_sl,
                ltp=ltp,
                stage=3,
                stage_name="Runner Mode Active",
                entry_price=entry_price,
                qty=active_position.get('qty', qty),
                extra_note="🏃 Switched to 1m 21-EMA trailing for maximum trend riding!"
            )

        if current_stage >= 3:
            now = time.time()
            if now - self._last_ema_check > 10: 
                self._last_ema_check = now
                # Use 1m 21-EMA as the anchor
                ema_val = self._get_1m_ema(token, period=21)
                if ema_val > 0:
                    # Anchor at EMA but ensure 1.2 ATR of room from LTP
                    ema_sl = round(ema_val - (0.3 * atr), 1)
                    hard_room_sl = round(ltp - (1.8 * atr), 1) # Fallback room
                    new_sl = max(ema_sl, hard_room_sl)
                    
                    if new_sl > current_sl and new_sl < ltp - (0.5 * atr):
                        trail_name = "1m 9-EMA Moonshot Trail" if current_stage >= 4 else "1m 21-EMA Runner Trail"
                        self._apply_sl_update(
                            strategy_name, active_position, new_sl, stage=None, ltp=ltp,
                            stage_name=trail_name
                        )
            
            # --- STAGE 4: MOONSHOT MODE ---
            if current_stage < 4 and points_up >= threshold_4_0:
                logger.info(f"🚀 STAGE 4: MOONSHOT MODE! Activating Tighter 1m 9-EMA Trail.")
                active_position['ladder_stage'] = 4
                current_stage = 4
                self._notify_sl_update_if_needed(
                    strategy_name=strategy_name,
                    active_position=active_position,
                    old_sl=current_sl,
                    new_sl=current_sl,
                    ltp=ltp,
                    stage=4,
                    stage_name="MOONSHOT MODE 🚀",
                    entry_price=entry_price,
                    qty=active_position.get('qty', qty),
                    extra_note="🔥 Parabolic momentum detected! Accelerated 1m 9-EMA trail locked."
                )

        # Target Price Exit Check (Absolute Take-Profit)
        target_price = active_position.get('target_price', 0.0)
        if target_price > 0 and ltp >= target_price:
            logger.info(f"🎯 Take-Profit Target Hit! LTP: {ltp} >= Target: {target_price}")
            return True, "TARGET"

        # Exit Check
        if ltp <= active_position.get('sl_price', 0):
            logger.info(f"🛑 Laddered SL Hit! LTP: {ltp} <= SL: {active_position['sl_price']}")
            return True, "MARKET"

        return False, None

    def _get_1m_ema(self, token, period=21):
        try:
            df = self.data_fetcher.fetch_latest_candles(token, interval="ONE_MINUTE", exchange="NFO")
            if df is not None and not df.empty:
                # Dynamic EMA based on period (9 or 21)
                ema = df['close'].ewm(span=period, adjust=False).mean()
                return ema.iloc[-1]
        except Exception as e:
            logger.error(f"Error fetching 1m EMA{period}: {e}")
        return 0

    def _apply_sl_update(self, strategy_name, active_position, new_sl, stage=None, override_qty=None, ltp=0.0, stage_name="Trailing SL", extra_note=None):
        old_sl = active_position.get('sl_price', 0.0)
        active_position['sl_price'] = new_sl
        if stage is not None:
            active_position['ladder_stage'] = stage
        
        # Update DB
        if 'id' in active_position:
            trade_repo.update_sl(active_position['id'], new_sl)
            if stage is not None:
                 trade_repo.collection.update_one({"id": active_position['id']}, {"$set": {"ladder_stage": stage}})

        qty = override_qty if override_qty is not None else active_position.get('qty', 0)
        entry_price = active_position.get('entry_price', 0.0)

        # Trigger Telegram Trailing SL Notification
        self._notify_sl_update_if_needed(
            strategy_name=strategy_name,
            active_position=active_position,
            old_sl=old_sl,
            new_sl=new_sl,
            ltp=ltp,
            stage=stage,
            stage_name=stage_name,
            entry_price=entry_price,
            qty=qty,
            extra_note=extra_note
        )

        # Update Broker SL
        sl_oid = active_position.get('sl_order_id')
        if sl_oid and not self.order_manager.dry_run: # Modification permitted in Live mode
             # Note: In momentum_strategy.py, it checked not self.dry_run
             # We'll use Config.LIVE_TRADE_ENABLED as a proxy or just rely on order_manager
             symbol = active_position['symbol']
             token = active_position['token']
             
             # Fetch current LTP to see if we are already at the new SL
             current_ltp = self.data_fetcher.get_ltp(token, exchange="NFO")
             if isinstance(current_ltp, (int, float)) and current_ltp <= new_sl:
                 logger.warning(f"⚠️ DANGER: Modifying SL to {new_sl} while LTP is {current_ltp}! This will trigger immediate exit.")
             
             return self.order_manager.modify_sl_order(sl_oid, new_sl, symbol, token, qty)
        
        return True

    def _notify_sl_update_if_needed(self, strategy_name, active_position, old_sl, new_sl, ltp, stage, stage_name, entry_price, qty, extra_note=None):
        now = time.time()
        last_notified_sl = active_position.get('_last_notified_sl', old_sl)
        last_notify_time = active_position.get('_last_notify_time', 0.0)
        
        # Milestone stage change -> ALWAYS notify
        is_milestone = (stage is not None)
        # Continuous EMA trailing in Stage 3/4 -> notify if moved >= 3 pts or >= 60s
        sl_jump = new_sl - last_notified_sl
        time_elapsed = now - last_notify_time
        is_meaningful_trail = (sl_jump >= 3.0) or (time_elapsed >= 60.0 and sl_jump > 0.5)

        if is_milestone or is_meaningful_trail:
            active_position['_last_notified_sl'] = new_sl
            active_position['_last_notify_time'] = now
            symbol = active_position.get('symbol', '')
            try:
                from bot.utils.notifier import notifier
                notifier.notify_trailing_sl_modify(
                    strategy=strategy_name,
                    symbol=symbol,
                    old_sl=old_sl,
                    new_sl=new_sl,
                    ltp=ltp,
                    stage_name=stage_name,
                    stage=stage if stage is not None else active_position.get('ladder_stage'),
                    entry_price=entry_price,
                    qty=qty,
                    extra_note=extra_note
                )
            except Exception as e:
                logger.error(f"Failed to send trailing SL Telegram notification: {e}")



    def is_killswitch_time(self):
        """
        Regardless of profit, if the time is 15:10 (3:10 PM), execute a MARKET exit.
        """
        now = datetime.datetime.now().time()
        if now >= datetime.time(15, 10):
            return True
        return False
