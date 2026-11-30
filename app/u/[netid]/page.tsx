import CampusApp from '@/components/campus-app';

export default async function PersonRoute({params}: {params: Promise<{netid: string}>}) {
  const {netid} = await params;
  return <CampusApp initialView="person" initialPerson={decodeURIComponent(netid)}/>;
}
