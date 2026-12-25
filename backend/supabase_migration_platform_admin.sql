begin;
-- User management goes through the backend service role.
revoke insert, update, delete on public.users from anon, authenticated;
alter table public.users drop constraint if exists users_role_check;
alter table public.users add constraint users_role_check
  check (role in ('owner', 'manager', 'hr_officer', 'cashier', 'staff', 'admin'));
alter table public.businesses add column if not exists status text not null
  default 'active' check (status in ('active', 'suspended'));
commit;
