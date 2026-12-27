import React, { lazy, Suspense, useRef } from "react";
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "@/lib/auth";
import { ThemeProvider } from "@/lib/theme";
import { UsageProvider } from "@/lib/usage";
import { withNext } from "@/lib/nextPath";
import AppShell from "@/components/AppShell";
import Today from "@/pages/Today";
import Login from "@/pages/Login";
import Register from "@/pages/Register";
import { ForgotPassword, ResetPassword } from "@/pages/PasswordReset";
import Home from "@/pages/Home";
import RouteMetadata from "@/components/RouteMetadata";
import "@/App.css";

const Subjects = lazy(() => import("@/pages/Subjects"));
const Circles = lazy(() => import("@/pages/Circles"));
const Checkout = lazy(() => import("@/pages/Checkout"));
const CircleInvite = lazy(() => import("@/pages/Circles").then(m => ({ default: m.CircleInvite })));
const SubjectDetail = lazy(() => import("@/pages/SubjectDetail"));
const LessonWorkspace = lazy(() => import("@/pages/LessonWorkspace"));
const Notebooks = lazy(() => import("@/pages/Notebooks"));
const Tasks = lazy(() => import("@/pages/Tasks"));
const FocusTimer = lazy(() => import("@/pages/FocusTimer"));
const Analytics = lazy(() => import("@/pages/Analytics"));
const Settings = lazy(() => import("@/pages/Settings"));
const Onboarding = lazy(() => import("@/pages/Onboarding"));
const Timetable = lazy(() => import("@/pages/Timetable"));
const Planner = lazy(() => import("@/pages/Planner"));
const Exams = lazy(() => import("@/pages/Exams"));
const Reviews = lazy(() => import("@/pages/Reviews"));
const Upgrade = lazy(() => import("@/pages/Upgrade"));
const Admin = lazy(() => import("@/pages/Admin"));
const Billing = lazy(() => import("@/pages/Billing"));
const AdminBilling = lazy(() => import("@/pages/AdminBilling"));
const PaymentSuccess = lazy(() => import("@/pages/Payment").then((module) => ({ default: module.PaymentSuccess })));
const PaymentCancel = lazy(() => import("@/pages/Payment").then((module) => ({ default: module.PaymentCancel })));
const Privacy = lazy(() => import("@/pages/Privacy"));
const Terms = lazy(() => import("@/pages/Terms"));

function RouteLoading() {
  return (
    <div className="min-h-screen grid place-items-center text-muted-foreground text-sm" role="status">
      Loading Syllo…
    </div>
  );
}

function HomeRoute() {
  const { user } = useAuth();
  if (user === undefined) return <RouteLoading />;
  if (user) return <Navigate to={user.onboarded === false ? "/onboarding" : "/today"} replace />;
  return <Home />;
}

// beforeSetup: a new student may pick a plan before finishing onboarding.
function Protected({ children, beforeSetup = false }) {
  const { user } = useAuth();
  const location = useLocation();
  if (user === undefined) {
    return <div className="min-h-screen grid place-items-center text-muted-foreground text-sm">Loading</div>;
  }
  if (!user) return <Navigate to={withNext("/login", location.pathname + location.search)} replace />;
  if (!beforeSetup && user.onboarded === false && location.pathname !== "/onboarding") {
    return <Navigate to="/onboarding" replace />;
  }
  return <AppShell key={user.user_id}>{children}</AppShell>;
}

function OnboardingRoute() {
  const { user } = useAuth();
  const { search } = useLocation();
  const flow = useRef({ owner: null, started: false });
  if (flow.current.owner !== user?.user_id) flow.current = { owner: user?.user_id, started: user?.onboarded === false };
  if (user?.onboarded === false) flow.current.started = true;
  if (user === undefined) return <div className="min-h-screen grid place-items-center text-muted-foreground text-sm">Loading</div>;
  if (!user) return <Navigate to="/login" replace />;
  if (user.onboarded && !flow.current.started && new URLSearchParams(search).get("guide") !== "1") return <Navigate to="/today" replace />;
  return <Onboarding />;
}

function AdminRoute({ children }) {
  const { user } = useAuth();
  if (user === undefined) return <div className="min-h-screen grid place-items-center text-muted-foreground text-sm">Loading</div>;
  if (!user) return <Navigate to="/login" replace />;
  if (user.role !== "admin") return <Navigate to="/today" replace />;
  return <AppShell key={user.user_id}>{children}</AppShell>;
}

export function AppRoutes() {
  return (
    <Suspense fallback={<RouteLoading />}>
      <RouteMetadata />
      <Routes>
        <Route path="/" element={<HomeRoute />} />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/forgot-password" element={<ForgotPassword />} />
        <Route path="/reset-password" element={<ResetPassword />} />
        <Route path="/join/:token" element={<CircleInvite />} />
        <Route path="/circles" element={<Protected><Circles /></Protected>} />
        <Route path="/checkout" element={<Protected beforeSetup><Checkout /></Protected>} />
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/terms" element={<Terms />} />
        <Route path="/pricing" element={<div className="min-h-screen bg-background text-foreground p-4 sm:p-8"><div className="max-w-6xl mx-auto"><Upgrade /></div></div>} />
        <Route path="/onboarding" element={<OnboardingRoute />} />
        <Route path="/payment/success" element={<PaymentSuccess />} />
        <Route path="/payment/cancel" element={<PaymentCancel />} />
        <Route path="/today" element={<Protected><Today /></Protected>} />
        <Route path="/subjects" element={<Protected><Subjects /></Protected>} />
        <Route path="/subjects/:id" element={<Protected><SubjectDetail /></Protected>} />
        <Route path="/lessons/:id" element={<Protected><LessonWorkspace /></Protected>} />
        <Route path="/timetable" element={<Protected><Timetable /></Protected>} />
        <Route path="/planner" element={<Protected><Planner /></Protected>} />
        <Route path="/exams" element={<Protected><Exams /></Protected>} />
        <Route path="/notebooks" element={<Protected><Notebooks /></Protected>} />
        <Route path="/tasks" element={<Protected><Tasks /></Protected>} />
        <Route path="/reviews" element={<Protected><Reviews /></Protected>} />
        <Route path="/timer" element={<Protected><FocusTimer /></Protected>} />
        <Route path="/analytics" element={<Protected><Analytics /></Protected>} />
        <Route path="/settings" element={<Protected><Settings /></Protected>} />
        <Route path="/upgrade" element={<Protected beforeSetup><Upgrade /></Protected>} />
        <Route path="/billing" element={<Protected beforeSetup><Billing /></Protected>} />
        <Route path="/admin/billing" element={<AdminRoute><AdminBilling /></AdminRoute>} />
        <Route path="/admin" element={<AdminRoute><Admin /></AdminRoute>} />
        <Route path="*" element={<Navigate to="/today" replace />} />
      </Routes>
    </Suspense>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <ThemeProvider>
        <UsageProvider>
          <BrowserRouter>
            <AppRoutes />
          </BrowserRouter>
        </UsageProvider>
      </ThemeProvider>
    </AuthProvider>
  );
}
